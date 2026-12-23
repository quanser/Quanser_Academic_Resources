cmake_minimum_required(VERSION 3.8)
project(qcar2_interfaces)

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

# find dependencies
find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(std_msgs REQUIRED)

# Note that need to set the PYTHONPATH env var even after sourcing ROS2 from /opt/ros
# For some reason the Python setuptools is not included in the ROS's Python path
# so have to do the following in the terminal:
#   PYTHONPATH=$PYTHONPATH:/usr/local/lib/python3.8/dist-packages
rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/MotorCommands.msg"
  "msg/BooleanLeds.msg"
  "msg/LaneEstimate.msg"
  "msg/Detection.msg"
  "msg/Detections.msg"
  "msg/BehaviourCommand.msg"
  DEPENDENCIES std_msgs
)

if(BUILD_TESTING)
  find_package(ament_lint_auto REQUIRED)
  # the following line skips the linter which checks for copyrights
  # comment the line when a copyright and license is added to all source files
  set(ament_cmake_copyright_FOUND TRUE)
  # the following line skips cpplint (only works in a git repo)
  # comment the line when this package is in a git repo and when
  # a copyright and license is added to all source files
  set(ament_cmake_cpplint_FOUND TRUE)
  ament_lint_auto_find_test_dependencies()
endif()

ament_package()
