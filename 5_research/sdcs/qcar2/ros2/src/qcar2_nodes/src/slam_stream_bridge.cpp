// slam_stream_bridge
//
// Connects to the LiDAR_SLAM_stream real-time model (Stream Server block,
// tcpip://localhost:18999) as a stream client, sends it the LiDAR scan and
// the car's odometry, and publishes the pose it returns for vehicle control.
//
// Stream protocol (from LiDAR_SLAM_stream.slx, see docs/LiDAR_SLAM_stream_protocol.md):
//
//   client -> model : 1005 doubles, little endian, sent atomically
//       [0    .. 499 ]  ranges   [m], first `count` valid, in capture order
//       [500  .. 999 ]  angles   [rad], counter-clockwise in the CAR frame
//                                (model: LIDAR_TH = 0, ANGLE_SIGN = +1)
//       [1000]          count    number of valid entries (0 = no new scan)
//       [1001]          speed    signed longitudinal speed from the encoder [m/s]
//       [1002]          steering front steering angle [rad]
//       [1003]          gyro_z   yaw rate [rad/s]
//       [1004]          enable   1 = run. Enables the model's Ackermann ESKF and
//                                LiDAR SLAM System subsystems, whose states reset
//                                when they are enabled again: 0 then 1 = reset
//                                (pose back to init_pose, i.e. the start pose).
//                                reset_input:=false sends the older 1004-value
//                                layout without it.
//
//   model -> client : 3 doubles, little endian
//       [x, y, theta]  pose of the point 0.12765 m ahead of the rear axle
//                      (model P.OUT_X), in the SLAM map frame. The map frame
//                      starts at the car's pose when the model started
//                      (init_pose = [0,0,0]).
//
// Published
//   /slam/pose  geometry_msgs/PoseStamped, frame "map", pose of base_link
//               (rear axle, the convention used by the rest of this stack),
//               in SDCS road map coordinates: the model's start-relative pose
//               is moved by the start pose (start_pose / start_point_x)
//   TF map -> base_link (publish_tf, default true) so RViz and other TF users work
//
// Reset (car stopped, placed on its start node):
//   ros2 param set /slam_stream_bridge reset true        or
//   ros2 service call /slam_stream_bridge/reset std_srvs/srv/Trigger
// sends enable = 0 for reset_hold seconds, then 1, and publishes no pose until
// reset_settle seconds later (the path follower holds the car stopped meanwhile).
// A new start pose for the reset: set start_node (needs node_poses, which the
// launch file fills from the SDCS road map) or start_pose first.
//
// Subscribed
//   /scan                  sensor_msgs/LaserScan        (lidar node)
//   /qcar2_joint           sensor_msgs/JointState       (encoder, counts/s)
//   /qcar2_imu             sensor_msgs/Imu              (gyro z)
//   /qcar2_motor_speed_cmd qcar2_interfaces/MotorCommands (steering command)
//
// Safety: this node never commands the car. If the model stops answering it
// stops publishing poses, and the path follower holds the car stopped once
// its pose goes stale.

#include <algorithm>
#include <chrono>
#include <cmath>
#include <limits>
#include <memory>
#include <string>
#include <vector>

#include "rclcpp/rclcpp.hpp"
#include "geometry_msgs/msg/pose_stamped.hpp"
#include "geometry_msgs/msg/transform_stamped.hpp"
#include "sensor_msgs/msg/imu.hpp"
#include "sensor_msgs/msg/joint_state.hpp"
#include "sensor_msgs/msg/laser_scan.hpp"
#include "std_srvs/srv/trigger.hpp"
#include "rcl_interfaces/msg/set_parameters_result.hpp"
#include "tf2_ros/transform_broadcaster.h"
#include "qcar2_interfaces/msg/motor_commands.hpp"

#include "quanser/quanser_errors.h"
#include "quanser/quanser_messages.h"
#include "quanser/quanser_persistent_stream.h"

using namespace std::chrono_literals;

namespace
{
constexpr int kNumPoints = 500;                              // fixed by the model's Selectors
constexpr int kSendSizeNoReset = 2 * kNumPoints + 4;         // 1004, model before the enable input
constexpr int kSendSize = 2 * kNumPoints + 5;                // 1005
constexpr int kIdxRanges = 0;
constexpr int kIdxAngles = kNumPoints;
constexpr int kIdxCount = 2 * kNumPoints;                    // 1000
constexpr int kIdxSpeed = kIdxCount + 1;                     // 1001
constexpr int kIdxSteer = kIdxCount + 2;                     // 1002
constexpr int kIdxGyro = kIdxCount + 3;                      // 1003
constexpr int kIdxEnable = kIdxCount + 4;                    // 1004
constexpr int kReceiveSize = 3;                              // x, y, theta

double wrap_to_pi(double a)
{
    a = std::fmod(a + M_PI, 2.0 * M_PI);
    if (a < 0.0) a += 2.0 * M_PI;
    return a - M_PI;
}
}  // namespace

class SlamStreamBridge : public rclcpp::Node
{
public:
    SlamStreamBridge()
    : Node("slam_stream_bridge")
    {
        uri_ = declare_parameter<std::string>("uri", "tcpip://localhost:18999");
        send_rate_ = declare_parameter<double>("send_rate", 100.0);
        // car-frame angle of a LaserScan angle of 0. The lidar node publishes in
        // base_scan, which sensor_frame_transform rotates by -pi from base_link.
        lidar_yaw_ = declare_parameter<double>("lidar_yaw", -M_PI);
        // The lidar node reverses the RPLidar's measurement order to make the scan
        // counter-clockwise, so capture order is the reverse of the array order.
        reverse_capture_order_ = declare_parameter<bool>("reverse_capture_order", true);
        range_min_ = declare_parameter<double>("range_min", 0.20);   // model P.R_MIN
        range_max_ = declare_parameter<double>("range_max", 10.0);   // model P.R_MAX
        scan_timeout_ = declare_parameter<double>("scan_timeout", 0.3);
        // encoder counts/s -> m/s: 720 counts x4 quadrature, gears 13*19/(70*37), wheel radius 0.033 m
        encoder_to_mps_ = declare_parameter<double>(
            "encoder_to_mps", (1.0 / (720.0 * 4.0)) * ((13.0 * 19.0) / (70.0 * 37.0)) * 2.0 * M_PI * 0.033);
        gyro_scale_ = declare_parameter<double>("gyro_scale", 1.0);  // use 0.0174533 if the IMU reports deg/s
        max_steering_ = declare_parameter<double>("max_steering", 0.6);   // the path follower's limit
        // the model reports the pose of a point this far ahead of the rear axle (P.OUT_X)
        pose_point_offset_x_ = declare_parameter<double>("pose_point_offset_x", 0.12765);
        // Where the car started, in SDCS road map coordinates [x m, y m, heading rad]:
        // normally the pose of the road map node it was placed on (the launch
        // files look it up from SDCSRoadMap with start_node). [0, 0, 0] keeps the
        // model's start-relative frame.
        start_pose_ = declare_parameter<std::vector<double>>("start_pose", {0.0, 0.0, 0.0});
        // which point of the car was placed on start_pose, in metres ahead of the
        // rear axle. Default 0: the rear axle sits on the node, the point the whole
        // stack tracks (/slam/pose is the rear axle too).
        start_point_x_ = declare_parameter<double>("start_point_x", 0.0);
        if (start_pose_.size() != 3)
        {
            RCLCPP_ERROR(get_logger(), "start_pose needs [x, y, theta], got %zu values; using [0, 0, 0]",
                         start_pose_.size());
            start_pose_ = {0.0, 0.0, 0.0};
        }
        // SDCS road map node poses [x0, y0, th0, x1, ...] (filled by the launch
        // file, in metres) so start_node can pick a start pose
        // at runtime; start_node -1 = use start_pose.
        node_poses_ = declare_parameter<std::vector<double>>("node_poses", std::vector<double>{});
        declare_parameter<int>("start_node", -1);
        apply_start_pose(start_pose_);

        // reset input of the model (value 1005, see the top of this file)
        reset_input_ = declare_parameter<bool>("reset_input", true);
        reset_hold_ = declare_parameter<double>("reset_hold", 0.3);      // s at enable = 0 (SLAM runs at 15 Hz)
        reset_settle_ = declare_parameter<double>("reset_settle", 0.2);  // s without poses after re-enabling
        declare_parameter<bool>("reset", false);                        // set true to reset
        frame_id_ = declare_parameter<std::string>("frame_id", "map");
        child_frame_id_ = declare_parameter<std::string>("child_frame_id", "base_link");
        publish_tf_ = declare_parameter<bool>("publish_tf", true);
        pose_timeout_ = declare_parameter<double>("pose_timeout", 0.5);

        send_size_ = reset_input_ ? kSendSize : kSendSizeNoReset;
        send_buffer_.assign(send_size_, 0.0);

        // ---- persistent stream, same pattern as Quanser's qbot_platform driver interface
        t_pstream_options options;
        options.size = sizeof(options);
        options.flags = PSTREAM_FLAG_LITTLE_ENDIAN | PSTREAM_FLAG_MULTITHREADED |
                        PSTREAM_FLAG_MINIMIZE_LATENCY | PSTREAM_FLAG_SEND_MOST_RECENT |
                        PSTREAM_FLAG_RECEIVE_MOST_RECENT;
        options.send_unit_size = sizeof(t_double);
        options.num_send_units = send_size_;
        options.send_buffer_size = 16384;      // must be >= 8 * 1005 = 8040 bytes
        options.send_fifo_size = 4;           // samples (whole packets)
        options.send_thread_attributes = NULL;
        options.receive_unit_size = sizeof(t_double);
        options.num_receive_units = kReceiveSize;
        options.receive_buffer_size = 1460;
        options.receive_fifo_size = 16;       // samples (whole poses)
        options.receive_thread_attributes = NULL;
        options.max_send_dimensions = NULL;
        options.num_send_dimensions = 0;
        options.max_receive_dimensions = NULL;
        options.num_receive_dimensions = 0;

        t_error result = pstream_connect(uri_.c_str(), &options, &stream_);
        if (result < 0)
        {
            RCLCPP_ERROR(get_logger(), "pstream_connect(%s) failed: %s", uri_.c_str(), error_text(result).c_str());
            throw std::runtime_error("could not create the stream to the SLAM model");
        }
        stream_open_ = true;
        RCLCPP_INFO(get_logger(), "Stream client created for %s (connects when the model is running), %d values%s",
                    uri_.c_str(), send_size_, reset_input_ ? " with the reset input" : " (no reset input)");

        // ---- ROS interfaces
        scan_sub_ = create_subscription<sensor_msgs::msg::LaserScan>(
            "/scan", rclcpp::SensorDataQoS(),
            std::bind(&SlamStreamBridge::scan_callback, this, std::placeholders::_1));
        joint_sub_ = create_subscription<sensor_msgs::msg::JointState>(
            "/qcar2_joint", rclcpp::SensorDataQoS(),
            [this](const sensor_msgs::msg::JointState & msg) {
                if (!msg.velocity.empty()) speed_ = msg.velocity[0] * encoder_to_mps_;
            });
        imu_sub_ = create_subscription<sensor_msgs::msg::Imu>(
            "/qcar2_imu", rclcpp::SensorDataQoS(),
            [this](const sensor_msgs::msg::Imu & msg) { gyro_z_ = msg.angular_velocity.z * gyro_scale_; });
        cmd_sub_ = create_subscription<qcar2_interfaces::msg::MotorCommands>(
            "/qcar2_motor_speed_cmd", 10,
            [this](const qcar2_interfaces::msg::MotorCommands & msg) {
                for (size_t i = 0; i < msg.motor_names.size() && i < msg.values.size(); ++i)
                    if (msg.motor_names[i] == "steering_angle")
                        steering_ = std::clamp(msg.values[i], -max_steering_, max_steering_);
            });

        reset_srv_ = create_service<std_srvs::srv::Trigger>(
            "~/reset",
            [this](const std::shared_ptr<std_srvs::srv::Trigger::Request>,
                   std::shared_ptr<std_srvs::srv::Trigger::Response> res) {
                res->success = reset_input_;
                res->message = reset_input_ ? "SLAM reset requested" : "reset_input is false: the model has no reset input";
                if (reset_input_) reset_requested_ = true;
            });
        param_cb_ = add_on_set_parameters_callback(
            std::bind(&SlamStreamBridge::on_set_parameters, this, std::placeholders::_1));

        pose_pub_ = create_publisher<geometry_msgs::msg::PoseStamped>("/slam/pose", 10);
        tf_broadcaster_ = std::make_unique<tf2_ros::TransformBroadcaster>(*this);

        auto period = std::chrono::duration<double>(1.0 / std::max(1.0, send_rate_));
        timer_ = create_wall_timer(std::chrono::duration_cast<std::chrono::nanoseconds>(period),
                                   std::bind(&SlamStreamBridge::step, this));
    }

    ~SlamStreamBridge() override
    {
        if (stream_open_)
        {
            pstream_close(stream_);
            stream_open_ = false;
        }
    }

private:
    static std::string error_text(t_error code)
    {
        char text[512];
        msg_get_error_messageA(NULL, code, text, sizeof(text));
        return std::to_string(code) + " (" + text + ")";
    }

    void scan_callback(const sensor_msgs::msg::LaserScan & scan)
    {
        // Pick kNumPoints beams evenly through one revolution, in capture order,
        // as the Simulink capture did (Selector 1:2:1000). Valid beams are packed
        // at the front; `count` says how many.
        const int n = static_cast<int>(scan.ranges.size());
        if (n == 0) return;
        const double rmin = std::max<double>(range_min_, scan.range_min);
        const double rmax = std::min<double>(range_max_, scan.range_max > 0 ? scan.range_max : range_max_);

        int count = 0;
        for (int j = 0; j < kNumPoints; ++j)
        {
            int idx = static_cast<int>(std::floor(static_cast<double>(j) * n / kNumPoints));
            if (idx >= n) idx = n - 1;
            const int k = reverse_capture_order_ ? (n - 1 - idx) : idx;
            const double r = scan.ranges[k];
            if (!std::isfinite(r) || r < rmin || r > rmax) continue;
            scan_ranges_[count] = r;
            scan_angles_[count] = wrap_to_pi(lidar_yaw_ + scan.angle_min + k * scan.angle_increment);
            ++count;
        }
        for (int j = count; j < kNumPoints; ++j)
        {
            scan_ranges_[j] = 0.0;
            scan_angles_[j] = 0.0;
        }
        scan_count_ = count;
        last_scan_time_ = now();
        have_scan_ = true;
    }

    // SLAM frame -> SDCS frame. The model starts its output point at (0, 0, 0)
    // (init_pose), so the rear axle starts at (-OUT_X, 0, 0) in the SLAM frame
    // and at start_pose o (-start_point_x, 0, 0) in the SDCS frame. Hence
    // T = start_pose o (OUT_X - start_point_x, 0, 0).
    void apply_start_pose(const std::vector<double> & pose)
    {
        start_pose_ = pose;
        const double d = pose_point_offset_x_ - start_point_x_;
        tf_th_ = start_pose_[2];
        tf_x_ = start_pose_[0] + d * std::cos(tf_th_);
        tf_y_ = start_pose_[1] + d * std::sin(tf_th_);
        RCLCPP_INFO(get_logger(), "Start pose (SDCS) x=%.3f y=%.3f theta=%.3f, car point %.3f m ahead of the rear axle",
                    start_pose_[0], start_pose_[1], start_pose_[2], start_point_x_);
    }

    rcl_interfaces::msg::SetParametersResult on_set_parameters(const std::vector<rclcpp::Parameter> & params)
    {
        rcl_interfaces::msg::SetParametersResult result;
        result.successful = true;
        for (const auto & p : params)
        {
            const auto & name = p.get_name();
            if (name == "reset")
            {
                if (p.as_bool())
                {
                    if (!reset_input_)
                    {
                        result.successful = false;
                        result.reason = "reset_input is false: the model has no reset input";
                    }
                    else
                    {
                        reset_requested_ = true;
                    }
                }
            }
            else if (name == "start_node")
            {
                const int64_t n = p.as_int();
                const int64_t count = static_cast<int64_t>(node_poses_.size() / 3);
                if (n < 0) continue;
                if (n >= count)
                {
                    result.successful = false;
                    result.reason = count == 0 ? "node_poses is empty (set by the launch file)"
                                               : "start_node must be 0.." + std::to_string(count - 1);
                    continue;
                }
                pending_start_pose_ = {node_poses_[3 * n], node_poses_[3 * n + 1], node_poses_[3 * n + 2]};
                RCLCPP_INFO(get_logger(), "start_node %ld: start pose [%.3f, %.3f, %.3f] applies at the next reset",
                            static_cast<long>(n), pending_start_pose_[0], pending_start_pose_[1], pending_start_pose_[2]);
            }
            else if (name == "start_pose")
            {
                const auto v = p.as_double_array();
                if (v.size() != 3)
                {
                    result.successful = false;
                    result.reason = "start_pose needs [x, y, theta]";
                    continue;
                }
                pending_start_pose_ = v;
                RCLCPP_INFO(get_logger(), "start_pose [%.3f, %.3f, %.3f] applies at the next reset", v[0], v[1], v[2]);
            }
            else if (name == "reset_input" || name == "uri" || name == "send_rate")
            {
                result.successful = false;
                result.reason = name + " can only be set at start";
            }
        }
        return result;
    }

    void update_reset()
    {
        const auto t = now();
        if (reset_requested_ && !resetting_)
        {
            reset_requested_ = false;
            resetting_ = true;
            have_pose_ = false;    // no "model stopped answering" warning for the planned gap
            reset_end_ = t + rclcpp::Duration::from_seconds(reset_hold_);
            settle_end_ = reset_end_ + rclcpp::Duration::from_seconds(reset_settle_);
            if (!pending_start_pose_.empty())
            {
                apply_start_pose(pending_start_pose_);
                pending_start_pose_.clear();
            }
            if (std::abs(speed_) > 0.05)
                RCLCPP_WARN(get_logger(), "Resetting SLAM while the car moves (%.2f m/s); the new map "
                            "starts at the start pose, so stop the car on its start node first", speed_);
            RCLCPP_INFO(get_logger(), "Resetting SLAM: enable = 0 for %.2f s, no poses for %.2f s",
                        reset_hold_, reset_hold_ + reset_settle_);
            // lower the trigger again, so `ros2 param set ... reset true` works next time
            set_parameter(rclcpp::Parameter("reset", false));
        }
        if (resetting_ && t >= settle_end_)
        {
            resetting_ = false;
            RCLCPP_INFO(get_logger(), "SLAM reset done");
        }
    }

    void step()
    {
        update_reset();
        const bool enable = !(resetting_ && now() < reset_end_);
        // ---- send: latest scan (or none if stale) + odometry
        const bool scan_fresh = have_scan_ && (now() - last_scan_time_).seconds() < scan_timeout_;
        for (int j = 0; j < kNumPoints; ++j)
        {
            send_buffer_[kIdxRanges + j] = scan_fresh ? scan_ranges_[j] : 0.0;
            send_buffer_[kIdxAngles + j] = scan_fresh ? scan_angles_[j] : 0.0;
        }
        send_buffer_[kIdxCount] = scan_fresh ? static_cast<double>(scan_count_) : 0.0;
        send_buffer_[kIdxSpeed] = speed_;
        send_buffer_[kIdxSteer] = steering_;
        send_buffer_[kIdxGyro] = gyro_z_;
        if (reset_input_)
            send_buffer_[kIdxEnable] = enable ? 1.0 : 0.0;

        t_int result = pstream_send(stream_, send_buffer_.data());
        if (result < 0 && result != -QERR_WOULD_BLOCK)
            report_link(false, "send", result);

        // ---- receive the pose (most recent only)
        t_double pose[kReceiveSize];
        result = pstream_receive(stream_, pose);
        if (result >= 0)
        {
            report_link(true, "receive", result);
            // while resetting the model holds its old pose, then starts over
            if (!resetting_)
                publish_pose(pose[0], pose[1], pose[2]);
        }
        else if (result != -QERR_WOULD_BLOCK)
        {
            report_link(false, "receive", result);
        }

        if (have_pose_ && (now() - last_pose_time_).seconds() > pose_timeout_ && !timeout_warned_)
        {
            RCLCPP_WARN(get_logger(), "No pose from the SLAM model for %.1f s; is LiDAR_SLAM_stream running?",
                        pose_timeout_);
            timeout_warned_ = true;
        }
        if (!scan_fresh)
            RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000,
                                 "No fresh /scan: sending count = 0 (SLAM runs on odometry only)");
    }

    void publish_pose(double x_out, double y_out, double th_slam)
    {
        if (!std::isfinite(x_out) || !std::isfinite(y_out) || !std::isfinite(th_slam)) return;
        // model output point -> rear axle (base_link), still in the SLAM frame
        const double xs = x_out - pose_point_offset_x_ * std::cos(th_slam);
        const double ys = y_out - pose_point_offset_x_ * std::sin(th_slam);
        // SLAM frame -> SDCS road map frame
        const double c = std::cos(tf_th_), s = std::sin(tf_th_);
        const double x = tf_x_ + c * xs - s * ys;
        const double y = tf_y_ + s * xs + c * ys;
        const double th = wrap_to_pi(tf_th_ + th_slam);

        const auto stamp = now();
        geometry_msgs::msg::PoseStamped msg;
        msg.header.stamp = stamp;
        msg.header.frame_id = frame_id_;
        msg.pose.position.x = x;
        msg.pose.position.y = y;
        msg.pose.orientation.z = std::sin(0.5 * th);
        msg.pose.orientation.w = std::cos(0.5 * th);
        pose_pub_->publish(msg);

        if (publish_tf_)
        {
            geometry_msgs::msg::TransformStamped t;
            t.header = msg.header;
            t.child_frame_id = child_frame_id_;
            t.transform.translation.x = x;
            t.transform.translation.y = y;
            t.transform.rotation = msg.pose.orientation;
            tf_broadcaster_->sendTransform(t);
        }
        have_pose_ = true;
        timeout_warned_ = false;
        last_pose_time_ = stamp;
    }

    void report_link(bool ok, const char * what, t_int code)
    {
        if (ok && !link_ok_)
            RCLCPP_INFO(get_logger(), "Connected to the SLAM model at %s", uri_.c_str());
        else if (!ok && link_ok_)
            RCLCPP_WARN(get_logger(), "Lost the SLAM model (%s: %s); retrying", what, error_text(code).c_str());
        else if (!ok)
            RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000,
                                 "Waiting for the SLAM model at %s (%s: %s)", uri_.c_str(), what,
                                 error_text(code).c_str());
        link_ok_ = ok;
    }

    // parameters
    std::string uri_;
    double send_rate_;
    double lidar_yaw_;
    bool reverse_capture_order_;
    double range_min_, range_max_;
    double scan_timeout_;
    double encoder_to_mps_;
    double gyro_scale_;
    double max_steering_;
    double pose_point_offset_x_;
    std::vector<double> start_pose_;
    double start_point_x_;
    double tf_x_ = 0.0, tf_y_ = 0.0, tf_th_ = 0.0;   // SLAM frame -> SDCS frame
    std::string frame_id_, child_frame_id_;
    bool publish_tf_;
    double pose_timeout_;
    std::vector<double> node_poses_;
    bool reset_input_ = true;
    double reset_hold_ = 0.3;
    double reset_settle_ = 0.2;
    int send_size_ = kSendSize;

    // reset state
    bool reset_requested_ = false;
    bool resetting_ = false;
    rclcpp::Time reset_end_{0, 0, RCL_ROS_TIME};
    rclcpp::Time settle_end_{0, 0, RCL_ROS_TIME};
    std::vector<double> pending_start_pose_;

    // stream
    t_pstream stream_{};
    bool stream_open_ = false;
    bool link_ok_ = false;
    std::vector<t_double> send_buffer_;

    // latest inputs
    double scan_ranges_[kNumPoints] = {0.0};
    double scan_angles_[kNumPoints] = {0.0};
    int scan_count_ = 0;
    bool have_scan_ = false;
    rclcpp::Time last_scan_time_{0, 0, RCL_ROS_TIME};
    double speed_ = 0.0;
    double steering_ = 0.0;
    double gyro_z_ = 0.0;

    bool have_pose_ = false;
    bool timeout_warned_ = false;
    rclcpp::Time last_pose_time_{0, 0, RCL_ROS_TIME};

    rclcpp::Subscription<sensor_msgs::msg::LaserScan>::SharedPtr scan_sub_;
    rclcpp::Subscription<sensor_msgs::msg::JointState>::SharedPtr joint_sub_;
    rclcpp::Subscription<sensor_msgs::msg::Imu>::SharedPtr imu_sub_;
    rclcpp::Subscription<qcar2_interfaces::msg::MotorCommands>::SharedPtr cmd_sub_;
    rclcpp::Publisher<geometry_msgs::msg::PoseStamped>::SharedPtr pose_pub_;
    rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr reset_srv_;
    rclcpp::node_interfaces::OnSetParametersCallbackHandle::SharedPtr param_cb_;
    std::unique_ptr<tf2_ros::TransformBroadcaster> tf_broadcaster_;
    rclcpp::TimerBase::SharedPtr timer_;
};

int main(int argc, char ** argv)
{
    rclcpp::init(argc, argv);
    try
    {
        rclcpp::spin(std::make_shared<SlamStreamBridge>());
    }
    catch (const std::exception & ex)
    {
        RCLCPP_FATAL(rclcpp::get_logger("slam_stream_bridge"), "%s", ex.what());
    }
    rclcpp::shutdown();
    return 0;
}
