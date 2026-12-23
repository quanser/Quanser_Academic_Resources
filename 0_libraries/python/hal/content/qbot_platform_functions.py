import numpy as np
import cv2
import json
import heapq
import itertools
import math

from pal.products.qbot_platform import QBotPlatformDriver
from pal.utilities.math import Calculus, Filter, wrap_to_pi
from scipy.ndimage import median_filter
from pal.utilities.stream import BasicStream
from quanser.common import Timeout
from quanser.image_processing import Lidar2DMatchScansGrid 
from hal.utilities.estimation import EKF

class QBPMovement():
    """ This class contains the functions for the QBot Platform such as
    Forward/Inverse Differential Drive Kinematics etc. """

    def __init__(self):
        self.WHEEL_RADIUS = QBotPlatformDriver.WHEEL_RADIUS      # radius of the wheel (meters)
        self.WHEEL_BASE = QBotPlatformDriver.WHEEL_BASE          # distance between wheel contact points on the ground (meters)
        self.WHEEL_WIDTH = QBotPlatformDriver.WHEEL_WIDTH        # thickness of the wheel (meters)
        self.ENCODER_COUNTS = QBotPlatformDriver.ENCODER_COUNTS  # encoder counts per channel
        self.ENCODER_MODE = QBotPlatformDriver.ENCODER_MODE      # multiplier for a quadrature encoder

    def diff_drive_inverse_velocity_kinematics(self, forSpd, turnSpd):
        """This function is for the differential drive inverse velocity
        kinematics for the QBot Platform. It converts provided body speeds
        (forward speed in m/s and turn speed in rad/s) into corresponding
        wheel speeds (rad/s)."""

        #------------Replace the following lines with your code---------------#
        wL = 0
        wR = 0
        #---------------------------------------------------------------------#
        return wL, wR

    def diff_drive_forward_velocity_kinematics(self, wL, wR):
        """This function is for the differential drive forward velocity
        kinematics for the QBot Platform. It converts provided wheel speeds
        (rad/s) into corresponding body speeds (forward speed in m/s and
        turn speed in rad/s)."""
        #------------Replace the following lines with your code---------------#
        forSpd = 0
        turnSpd = 0
        #---------------------------------------------------------------------#
        return forSpd, turnSpd

class QBPVision():
    def __init__(self):
        self.imageCriteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    def undistort_img(self,distImgs,cameraMatrix,distCoefficients):
        """
        This function undistorts a general camera, given the camera matrix and
        coefficients.
        """

        undist = cv2.undistort(distImgs,
                               cameraMatrix,
                               distCoefficients,
                               None,
                               cameraMatrix)
        return undist

    def df_camera_undistort(self, image):
        """
        This function undistorts the downward camera using the camera
        intrinsics and coefficients."""
        CSICamIntrinsics = np.array([[419.36179672, 0, 292.01381114],
                                     [0, 420.30767196, 201.61650657],
                                     [0, 0, 1]])
        CSIDistParam = np.array([-7.42983302e-01,
                                 9.24162996e-01,
                                 -2.39593372e-04,
                                 1.66230745e-02,
                                 -5.27787439e-01])
        undistortedImage = self.undistort_img(
                                                image,
                                                CSICamIntrinsics,
                                                CSIDistParam
                                                )
        return undistortedImage

    def subselect_and_threshold(self, image, rowStart, rowEnd, minThreshold, maxThreshold):
        """
        This function subselects a horizontal slice of the input image from
        rowStart to rowEnd for all columns, and then thresholds it based on the
        provided min and max thresholds. Returns the binary output from
        thresholding."""

        #------------Replace the following lines with your code---------------#
        subImage = None
        binary = None
        #---------------------------------------------------------------------#

        return binary

    def image_find_objects(self, image, connectivity, minArea, maxArea):
        """
        This function implements connected component labeling on the provided
        image with the desired connectivity. From the list of blobs detected,
        it returns the first blob that fits the desired area criteria based
        on minArea and maxArea provided. Returns the column and row location
        of the blob centroid, as well as the blob's area. """

        col = 0
        row = 0
        area = 0

        #------------Replace the following lines with your code---------------#

        (labels, ids, values, centroids) = None
        #---------------------------------------------------------------------#

        #-------------Uncomment the following 12 lines of code----------------#

        # for idx, val in enumerate(values):
        #     if val[4]>minArea and val[4] < maxArea:
        #         value = val
        #         centroid = centroids[idx]
        #         col = centroid[0]
        #         row = centroid[1]
        #         area = value[4]
        #         break
        #     else:
        #         col = None
        #         row = None
        #         area = None
        #---------------------------------------------------------------------#

        return col, row, area

    def line_to_speed_map(self, sampleRate, saturation):

        integrator   = Calculus().integrator(dt = sampleRate, saturation=saturation)
        derivative   = Calculus().differentiator(dt = sampleRate)
        next(integrator)
        next(derivative)
        forSpd, turnSpd = 0, 0
        offset = 0

        while True:
            col, kP, kD = yield forSpd, turnSpd

            if col is not None:
                #-----------Complete the following lines of code--------------#
                error = 0
                angle = np.arctan2(0, 0)
                turnSpd = 0 * angle + 0 * derivative.send(angle)
                forSpd = 0
                #-------------------------------------------------------------#
                offset = integrator.send(25*turnSpd)



class QBPRanging():
    def __init__(self):
        pass

    def adjust_and_subsample(self, ranges, angles,end=-1,step=4):

        # correct angles data
        angles_corrected = -1*angles + np.pi/2
        # return every 4th sample
        return ranges[0:end:step], angles_corrected[0:end:step]

    def correct_lidar(self, lidarPosition, ranges, angles):

        # Add code to convert lidar data from polar into cartesian 
        # and add lidar position


        # Complete the following code to convert back to polar coordinates
        ranges_c=None
        angles_c=None
        #---------------------------------------------------------#

        return ranges_c, angles_c

    def detect_obstacle(self, ranges, angles, forSpd, forSpeedGain, turnSpd, turnSpeedGain, minThreshold, obstacleNumPoints):

        halfNumPoints = 205
        quarterNumPoints = round(halfNumPoints/2)

        # Grab the first half of ranges and angles representing 180 degrees
        frontRanges = ranges[0:halfNumPoints]
        frontAngles = angles[0:halfNumPoints]

        # Starting index in top half          1     West
        # Mid point in west quadrant         51     North-west
        # Center index in top half          102     North
        # Mid point in east quadrant     51+102     North-east
        # Ending index in top half          205     East

        ### Section 1 - Dynamic Focus Region ###

        #-------Replace the following line with your code---------#
        # Determine the start of the focus region 
        startingIndex = 0
        #---------------------------------------------------------#

        # Setting the upper and lower bound such that the starting index 
        # is always in the first quarant
        if startingIndex < 0:
            startingIndex = 0
        elif startingIndex > 102:
            startingIndex = 102

        # Pick quarterNumPoints in ranges and angles from the front half
        # this will be the region you monitor for obstacles
        monitorRanges = frontRanges[startingIndex:startingIndex+quarterNumPoints]
        monitorAngles = frontAngles[startingIndex:startingIndex+quarterNumPoints]

        ### Section 2 - Dynamic Stop Distance ###

        #-------Replace the following line with your code---------#
        # Determine safetyThreshold based on Forward Speed 
        safetyThreshold = 1

        #---------------------------------------------------------#


        # At angles corresponding to monitorAngles, pick uniform ranges based on
        # a safety threshold
        safetyAngles = monitorAngles
        safetyRanges = safetyThreshold*monitorRanges/monitorRanges


        ### Section 3 - Obstacle Detection ###


        #-------Replace the following line with your code---------#
        # Total number of obstacles detected between 
        # minThreshold & safetyThreshold
        # Then determine obstacleFlag based on obstacleNumPoints

        obstacleFlag = 0

        #---------------------------------------------------------#


        # Lidar Ranges and Angles for plotting (both scan & safety zone)
        plottingRanges = np.append(monitorRanges, safetyRanges)
        plottingAngles = np.append(monitorAngles, safetyAngles)

        return plottingRanges, plottingAngles, obstacleFlag


class QBPLocalization():
    """ This class contains the functions for the QBot Platform 
        for localization using lidar data """
    def __init__(self, resolution=20, max_range=5):
        self.lidarScanMatch = Lidar2DMatchScansGrid(resolution=resolution, max_range=max_range)
        self.pose = np.array([0.0,0.0,0.0],dtype=np.float32)
        self.score = np.array([0.0],dtype=np.float32)
        self.covariance = np.eye(3,dtype=np.float32)
        self.prevPose =  np.array([0.0,0.0,0.0],dtype=np.float32)

        self.refRanges = None
        self.refAngles = None
        self.refXY = None
        self.refSaved = False # flag for whether reference scan has been saved 

    def save_ref(self, rangesIn, anglesIn):
        """ This function saves input LiDAR data as a reference scan"""
        self.refSaved = False

        if rangesIn is not None and anglesIn is not None:

            # Modify the code below-------------------------------------------#
            # save reference scan
            # self.refRanges = 
            # self.refAngles = 
            # ----------------------------------------------------------------#

            # set flag 
            self.refSaved = True

            # initialize generator that converts each scan point to Cartesian  
            self.refXY = self.polar_to_cartesian(self.refRanges, self.refAngles)

        return self.refSaved

    def polar_to_cartesian(self, rangesIn, anglesIn):
        """ This generator converts polar coordinates
            to Cartesian """
        idx = 0
        while True:
            yield [rangesIn[idx]*np.cos(anglesIn[idx]), 
                   rangesIn[idx]*np.sin(anglesIn[idx])]
            idx = (idx+4)%len(rangesIn) # plot every 4th point 

    def scan_match(self, ranges, angles, transRange=(3.0, 3.0), rotRange=2*np.pi):
        """ This function checks for a saved reference scan and then runs
            the match method to find the transformation between the current scan"""
        if not self.refSaved:
            return False
        else:
            # Modify the code below ------------------------------------------#
            newMatch = self.lidarScanMatch.match(ref_ranges=None, 
                                            ref_angles=None, 
                                            num_ref_points = None,
                                            ranges = None, 
                                            angles = None, 
                                            num_points = None,
                                            initial_pose = None, 
                                            translation_search_range = np.array(transRange, dtype=np.float32), 
                                            rotation_search_range = rotRange,
                                            pose=self.pose, 
                                            score=self.score, 
                                            covariance=self.covariance)

            # save pose estimate 
            # self.prevPose = 
            # ----------------------------------------------------------------#

            # iterate to the next point in the reference scan
            self.refX, self.refY = next(self.refXY)

    def terminate(self):
        self.lidarScanMatch.close()

class QBPFusion():
    def __init__(self):
        pass

    def complementary_filter(self, dt, x0=0):
        """Complementary filter combining a rate and a correction signal,
        applying a low-pass path to the rate signal and a high-pass path
        to the correction signal.

        Parameters
        ----------
        dt : float
            Sampling time (s).
        x0 : float
            Initial condition for the error-integral (bias) state.

        Receives
        --------
        tuple[float, float, float, float] : (rate, correction, k_p, k_i)
            rate : float
                Signal to be low-pass filtered (e.g., from a gyroscope
                or accelerometer).
            correction : float
                Signal to be high-pass filtered (e.g., from a camera or
                wheel odometry).
            k_p : float
                Proportional gain.
            k_i : float
                Integral gain.

        Yields
        ------
        float
            Filtered output signal (the estimate).
        """

        estimate = 0
        temp = 0
        integratedError = 0
        integratorRate = Calculus().integrator(dt, integrand=x0)
        integratorTuner = Calculus().integrator(dt, integrand=0)
        next(integratorRate)
        next(integratorTuner)
        while True:
            rate, correction, kP, kI = yield estimate
            error = estimate - correction
            integratedError = integratorTuner.send(error)
            # Complete the code below to add an integral correction 
            temp = rate - (kP*error)
            estimate = integratorRate.send(temp)

class QBotEKF:
    """An EKF designed to estimate the position and orientation of a QBot.

    This implementation follows the MATLAB-based approach for QBot differential drive
    robots, using a threshold-based switching between curved and straight-line motion
    models for improved accuracy at low angular velocities.

    Attributes:
        ekf (EKF): Extended Kalman filter for pose estimation [x, y, theta].
        omega_threshold (float): Threshold for switching between motion models (rad/s).
        x_hat (ndarray): State estimate vector [x; y; theta].
    """

    def __init__(
            self,
            x_0,
            omega_threshold=0.02,
            Q_ekf=None,
            R_ekf=None
        ):
        """Initialize QBotEKF with initial state and noise covariance matrices.

        Args:
            x_0 (ndarray): Initial state vector [x, y, theta].
            omega_threshold (float, optional): Angular velocity threshold for motion
                model switching. Below this, uses straight-line approximation.
                Default: 0.02 rad/s
            Q_ekf (ndarray, optional): EKF process noise covariance matrix (3x3).
                Default: 0.0075 * I(3)
            R_ekf (ndarray, optional): EKF measurement noise covariance matrix (3x3).
                Default: 0.001 * I(3)
        """

        # Set default noise covariances if not provided
        if Q_ekf is None:
            Q_ekf = 0.0075 * np.eye(3)
        if R_ekf is None:
            R_ekf = 0.001 * np.eye(3)

        x_0 = np.squeeze(x_0)

        # Initialize the EKF with full pose state [x, y, theta]
        self.ekf = EKF(
            x_0=x_0,
            P_0=0.01 * np.eye(3),
            Q=Q_ekf,
            R=R_ekf,
            f=self.f,
            J_f=self.J_f,
            h=self.h,
            J_h=self.J_h
        )

        self.omega_threshold = omega_threshold
        self.x_hat = self.ekf.x_hat

    def f(self, x, u, dt):
        """Motion model for the differential drive robot.

        Implements exact kinematic model with threshold-based switching between
        curved motion (omega > threshold) and straight-line approximation.

        Args:
            x (ndarray): State vector [x, y, theta] (3x1).
            u (ndarray): Control input vector [v, omega] (2x1).
                v: linear velocity (m/s)
                omega: angular velocity (rad/s)
            dt (float): Time step in seconds.

        Returns:
            ndarray: Updated state vector after applying motion model (3x1).
        """

        v = u[0, 0] if u.ndim > 1 else u[0]
        omega = u[1, 0] if u.ndim > 1 else u[1]
        theta_k = x[2, 0]

        if np.abs(omega) > self.omega_threshold:
            # Exact curved motion model
            # X(k+1) = X(k) - (v/omega)*sin(theta) + (v/omega)*sin(theta + omega*dt)
            # Y(k+1) = Y(k) + (v/omega)*cos(theta) - (v/omega)*cos(theta + omega*dt)
            # theta(k+1) = theta(k) + omega*dt

            theta_next = theta_k + omega * dt

            x_pred = x + np.array([
                [-(v / omega) * np.sin(theta_k) + (v / omega) * np.sin(theta_next)],
                [(v / omega) * np.cos(theta_k) - (v / omega) * np.cos(theta_next)],
                [omega * dt]
            ])
        else:
            # Straight-line approximation (avoids division by zero)
            # This is valid when omega ≈ 0
            x_pred = x + np.array([
                [v * np.cos(theta_k) * dt],
                [v * np.sin(theta_k) * dt],
                [omega * dt]
            ])

        # Normalize predicted heading to [-pi, pi]
        x_pred[2, 0] = wrap_to_pi(x_pred[2, 0])

        return x_pred

    def J_f(self, x, u, dt):
        """Jacobian matrix of the motion model.

        Computes the linearization of the motion model about the current state.
        Uses threshold-based switching for consistency with f().

        Args:
            x (ndarray): State vector [x, y, theta] (3x1).
            u (ndarray): Control input vector [v, omega] (2x1).
            dt (float): Time step in seconds.

        Returns:
            ndarray: Jacobian matrix (3x3).
        """

        v = u[0, 0] if u.ndim > 1 else u[0]
        omega = u[1, 0] if u.ndim > 1 else u[1]
        theta_k = x[2, 0]

        if np.abs(omega) > self.omega_threshold:
            # Jacobian for curved motion model
            theta_next = theta_k + omega * dt

            F = np.array([
                [1, 0, -(v / omega) * np.cos(theta_k) + (v / omega) * np.cos(theta_next)],
                [0, 1, -(v / omega) * np.sin(theta_k) + (v / omega) * np.sin(theta_next)],
                [0, 0, 1]
            ])
        else:
            # Jacobian for straight-line approximation
            F = np.array([
                [1, 0, -v * np.sin(theta_k) * dt],
                [0, 1, v * np.cos(theta_k) * dt],
                [0, 0, 1]
            ])

        return F

    def h(self, x, dt=None):
        """Measurement model (identity for direct state observation).

        Assumes direct measurement of position and heading from GPS/compass or
        localization algorithm.

        Args:
            x (ndarray): State vector [x, y, theta] (3x1).
            dt (float, optional): Time step (unused for linear measurement model).

        Returns:
            ndarray: Predicted measurement vector [x, y, theta] (3x1).
        """
        return x

    def J_h(self, x, dt=None):
        """Jacobian of the measurement model.

        Since measurement model is identity (direct observation), Jacobian is identity.

        Args:
            x (ndarray): State vector [x, y, theta] (3x1).
            dt (float, optional): Time step (unused).

        Returns:
            ndarray: Jacobian matrix (identity, 3x3).
        """
        return np.eye(3)

    def update(self, u=None, dt=None, lidar_pose=None):
        """Update the EKF state estimate using control input and LiDAR measurements.

        Orchestrates the predict and correct steps of the EKF. Supports scenarios
        with or without LiDAR localization measurements.

        Args:
            u (ndarray, optional): Control input vector [v, omega].
                v: linear velocity from odometry (m/s)
                omega: angular velocity from gyroscope or odometry (rad/s)
            dt (float, optional): Time step in seconds.
            lidar_pose (ndarray, optional): LiDAR scan-matched pose measurement [x, y, theta].
                If None, prediction-only update is performed.
        """

        # Prediction step
        if dt is not None and u is not None:
            self.ekf.predict(u, dt)
            self.ekf.x_hat[2, 0] = wrap_to_pi(self.ekf.x_hat[2, 0])

        # Correction step (measurement update)
        if lidar_pose is not None:
            lidar_pose = np.squeeze(lidar_pose)

            # Handle both 1D and 2D input
            if lidar_pose.ndim == 0:
                lidar_pose = lidar_pose.reshape((1, 1))
            elif lidar_pose.ndim == 1:
                lidar_pose = lidar_pose.reshape((len(lidar_pose), 1))

            # Normalize innovation for heading component to [-pi, pi]
            # This prevents "wrapping" errors when heading crosses -pi or pi
            z_pred = self.ekf.h(self.ekf.x_hat)
            innovation = lidar_pose - z_pred
            innovation[2, 0] = wrap_to_pi(innovation[2, 0])

            # Reconstruct measurement with normalized innovation
            lidar_pose_normalized = z_pred + innovation

            self.ekf.correct(lidar_pose_normalized, dt)
            self.ekf.x_hat[2, 0] = wrap_to_pi(self.ekf.x_hat[2, 0])

        # Update public state estimate
        self.x_hat = self.ekf.x_hat

class QBPPositionControl:
    """Position control functions for steering the QBot Platform toward
    waypoints.

    Contains a waypoint selector and several steering controllers
    (sequential, simultaneous, pure pursuit, and a hybrid custom
    controller). Each controller yields body forward speed (m/s) and
    body turn speed (rad/s) commands.

    Poses are expressed as [x, y, theta] in the map frame, where the
    origin and zero heading correspond to the robot's pose when the LiDAR
    reference scan was taken. Positive theta and positive turn speed are
    counterclockwise (turning left).
    """

    def __init__(self):
        return
    def select_wp(self, threshold):
        """ Tracks progress along a list of waypoints and increments to the next
        waypoint if distance from current waypoint has exceeded threshold

        Parameters
        ----------
        threshold : float
            Distance threshold (m). The robot is considered to have reached the
            current target when its distance to the target is less than this 
            value.

        Receives
        --------
        tuple[array_like, ndarray] : (currPos, waypoints)
            currPos : array_like
                Current pose estimate [x, y, theta] in (m, m, rad).
            waypoints : ndarray
                N x 2 array of waypoint coordinates, one [x, y] row per
                waypoint (m).

        Yields
        ------
        tuple[ndarray, ndarray] : (currWaypoint, prevWaypoint)
            currWaypoint : ndarray
                [x, y] coordinates of the current target waypoint (m).
            prevWaypoint : ndarray
                [x, y] coordinates of the waypoint preceding the current
                target (m). When the current target is waypoints[0], this is
                the last waypoint in the list.
            """
        idx, prevIdx = 0, 0
        currWaypoint, prevWaypoint = np.array([0,0]), np.array([0,0])
        while True:
            currPos, waypoints = yield currWaypoint, prevWaypoint

            # Complete the code below to go to the next waypoint index
            # if the current pos is less than threshold distance 
            # of the current waypoint
            # if (condition to increment idx)
                # increment idx
            # prevIdx =

            currWaypoint = waypoints[idx,:]
            prevWaypoint = waypoints[prevIdx,:]

    def sequential_steer(self, dt, headingThreshold, fwdSpd, turnSpd):
        """Generator for sequential steering toward a target waypoint.

        The robot either drives straight or turns in place depending on whether 
        the heading error exceeds the threshold value

        Parameters
        ----------
        dt : float
            Sample time (s) used to initialize the low-pass filter.
        headingThreshold : float
            Heading error magnitude (rad) below which the robot drives
            straight instead of turning in place.
        fwdSpd : float
            Forward speed command (m/s) used while driving straight.
        turnSpd : float
            Turn speed magnitude (rad/s) used while turning in place.

        Receives
        --------
        tuple[float, ndarray, ndarray] : (dt, currPos, currWpt)
            dt : float
                Sample time for the current step (s).
            currPos : ndarray
                Current pose estimate [x, y, theta] in (m, m, rad).
            currWpt : ndarray
                [x, y] coordinates of the target waypoint (m).

        Yields
        ------
        tuple[float, float] : (fwdSpdCmd, turnSpdCmd)
            fwdSpdCmd : float
                Body forward speed command (m/s).
            turnSpdCmd : float
                Body turn speed command (rad/s).
        """
        turnLowPassFilter = Filter().low_pass_second_order(10, dt)
        next(turnLowPassFilter)
        fwdSpdCmd, turnSpdCmd = 0, 0
        while True:
            dt, currPos, currWpt = yield fwdSpdCmd, turnSpdCmd
            posErr = currWpt - currPos[0:2]

            # Complete the code below to calculate the unwrapped heading error
            headingErrUnwrapped = 0

            # Complete the code below to wrap heading error to -pi to pi range
            # and save the wrapped error to headingErr
            headingErr = 0

            headingErrFiltered = turnLowPassFilter.send(headingErr)

            # Complete the code below to check the heading, then set the forward
            # and turn speeds to turns in place or drives forward accordingly
            # if (heading error is within threshold):
                # fwdSpdCmd =
                # turnSpdCmd =
            # else:
                # fwdSpdCmd = 
                # turnSpdCmd =

    def simultaneous_steer(self, dt, fwdKp, fwdKd, turnKp, turnKd):
        """Generator for simultaneous steering toward a target waypoint.

        Forward speed and turn speed are controlled at the same time by two
        independent PD controllers.

        Parameters
        ----------
        dt : float
            Sample time (s) used to initialize the filters and
            differentiators.
        fwdKp : float
            Proportional gain on distance error.
        fwdKd : float
            Derivative gain on distance error.
        turnKp : float
            Proportional gain on heading error.
        turnKd : float
            Derivative gain on heading error.

        Receives
        --------
        tuple[float, ndarray, ndarray] : (dt, currPos, currWpt)
            dt : float
                Sample time for the current step (s).
            currPos : ndarray
                Current pose estimate [x, y, theta] in (m, m, rad).
            currWpt : ndarray
                [x, y] coordinates of the target waypoint (m).

        Yields
        ------
        tuple[float, float] : (fwdSpdCmd, turnSpdCmd)
            fwdSpdCmd : float
                Body forward speed command (m/s).
            turnSpdCmd : float
                Body turn speed command (rad/s).
        """

        fwdDiff = Calculus().differentiator_variable(dt)
        next(fwdDiff)
        turnDiff = Calculus().differentiator_variable(dt)
        next(turnDiff)
        fwdLowPassFilter = Filter().low_pass_second_order(10, dt)
        next(fwdLowPassFilter)
        turnLowPassFilter = Filter().low_pass_second_order(10, dt)
        next(turnLowPassFilter)
        fwdSpdCmd, turnSpdCmd = 0, 0

        while True:
            dt,currPos, currWpt = yield fwdSpdCmd, turnSpdCmd
            posErr = currWpt - currPos[0:2]

            posErrNorm = np.linalg.norm(posErr)
            posErrNormFiltered = fwdLowPassFilter.send(posErrNorm)
            # Forward speed controller
            fwdSpdCmd = fwdKp*posErrNormFiltered + fwdKd*fwdDiff.send((posErrNormFiltered,dt))

            # Complete the code below to calculate the unwrapped heading error
            headingErrUnwrapped = 0

            # Complete the code below to wrap heading error to -pi to pi range
            # and save the wrapped error to headingErr
            headingErr = 0
            headingErrFiltered = turnLowPassFilter.send(headingErr)

            # Complete the code below to calculate the turn speed command
            # turnSpdCmd =

    def pure_pursuit(self, currXY, prevWpt, currWpt, L):
        """
        Compute the pure pursuit point on the segment from prevWpt to currWpt.

        Parameters
        ----------
        currXY : ndarray
            Robot position [x, y] (m).
        prevWpt : ndarray
            [x, y] coordinates of the previous waypoint (m).
        currWpt : ndarray
            [x, y] coordinates of the current target waypoint (m).
        L : float
            Lookahead distance, the radius of a circle centered on the robot (m).

        Returns
        -------
        ndarray
            [x, y] coordinates of the pursuit point (m).
        """

        # =====================================================================
        # Define the direction vector along the path segment
        # =====================================================================
        vecPath = currWpt - prevWpt
        pathLength = np.linalg.norm(vecPath)

        # Handle degenerate case: waypoints are coincident
        if pathLength < 1e-6:
            return np.asarray(currWpt, dtype=float).copy()

        # Complete the code below to find the unit direction vector between waypoints
        uPath = 0

        # =====================================================================
        # Find intersection of lookahead circle with path segment
        # =====================================================================
        # Parameterize the path segment as: P = prevWpt + s*u
        # where s is in [0, path_length]
        #
        # The lookahead circle is: ||P - currPos||^2 = L^2
        #
        # Substituting the parameterized path into the circle equation:
        # ||prevWpt + s*u - currPos||^2 = L^2

        # Let currXYToPrevWpt = prevWpt - currPos
        currXYToPrevWpt = prevWpt - currXY

        # ||currXYToPrevWpt + s*u||^2 = L^2

        # Expand and use ||u||^2 = 1 to rearrange into quadratic form

        # Modify the code below with the expressions for the coefficients of 
        # quadratic equation a*s^2 + b*s + c = 0
        a = 1
        b = 1
        c = 1

        # Discriminant
        discriminant = b**2 - 4*a*c

        # Handle case where circle does not intersect path (no solution)
        if discriminant < 0:
            # Robot is too far from path; compute pursuit point as distance L
            # away from robot in direction of next waypoint
            vecToCurrWpt = currWpt - currXY
            distToCurrWpt = np.linalg.norm(vecToCurrWpt)

            if distToCurrWpt < 1e-6:
                # Robot is at goal; no valid pursuit point
                pursuitPt = currXY.copy()
            else:
                # Unit direction toward current waypoint
                uToCurrWpt = vecToCurrWpt / distToCurrWpt

                # Pursuit point is distance L along this direction
                pursuitPt = currXY + L * uToCurrWpt
        else:
            # Two potential solutions
            sqrt_discriminant = np.sqrt(discriminant)
            s1 = (-b - sqrt_discriminant) / (2*a)
            s2 = (-b + sqrt_discriminant) / (2*a)

            # Complete the code to clamp both solutions to valid segment range [0, path_length]
            # s1 =
            # s2 = 

            # Modify the code below to choose the intersection point that is
            # farther along the path and set it to s
            s = 0

            # Compute pursuit point
            pursuitPt = prevWpt + s * uPath

        return pursuitPt

    def pursuit_steer(self, dt, turnKp, turnKd, lookahead):
        """Generator for pure pursuit steering along the path between two
        waypoints.

        At each step, a pursuit point is computed with pure_pursuit() at a 
        lookahead distance `lookahead` from the robot along the segment from 
        prevWpt to currWpt

        Parameters
        ----------
        dt : float
            Initial sample time (s) used to initialize the filter and
            differentiator.
        turnKp : float
            Proportional gain on heading error.
        turnKd : float
            Derivative gain on heading error.
        lookahead : float
            Lookahead distance used to find the pursuit point (m).

        Receives
        --------
        tuple[float, ndarray, ndarray, ndarray] : (dtSample, currPos, prevWpt, currWpt)
            dtSample : float
                Sample time for the current step (s).
            currPos : ndarray
                Current pose estimate [x, y, theta] in (m, m, rad).
            prevWpt : ndarray
                [x, y] coordinates of the previous waypoint (m).
            currWpt : ndarray
                [x, y] coordinates of the current target waypoint (m).

        Yields
        ------
        tuple[float, float, ndarray] : (fwdSpdCmd, turnSpdCmd, pursuitPt)
            fwdSpdCmd : float
                Body forward speed command (m/s).
            turnSpdCmd : float
                Body turn speed command (rad/s).
            pursuitPt : ndarray
                [x, y] coordinates of the pursuit point (m), for plotting.
        """
        turnDiff = Calculus().differentiator_variable(dt)
        next(turnDiff)
        turnLowPassFilter = Filter().low_pass_second_order_variable(8,dt)
        next(turnLowPassFilter)
        fwdSpdCmd, turnSpdCmd = 0, 0
        pursuitPt = [0,0]
        while True:
            dtSample, currPos,  prevWpt, currWpt = yield fwdSpdCmd, turnSpdCmd, pursuitPt

            pursuitPt = self.pure_pursuit(np.array(currPos[0:2]), prevWpt, currWpt, lookahead)

            posErr = pursuitPt - currPos[0:2]

            # Complete the code below to calculate the unwrapped heading error
            headingErrUnwrapped = 0

            # Complete the code below to wrap heading error to -pi to pi range
            # and save the wrapped error to headingErr
            headingErr = 0

            headingErrFiltered = turnLowPassFilter.send((headingErr,dtSample))
            headingErrRate = turnDiff.send((headingErrFiltered,dtSample))

            fwdSpdCmd = 0.1*np.cos(headingErr)+0.1
            turnSpdCmd = turnKp*headingErrFiltered + turnKd*headingErrRate

    def custom_steer(self, dt):
        """
        Define your custom steering controller in this function. 
        """

        fwdSpdCmd, turnSpdCmd = 0, 0
        pursuitPt = [0,0]
        while True:
            dt, currPos, prevWpt, currWpt = yield fwdSpdCmd, turnSpdCmd, pursuitPt
            fwdSpdCmd = 0
            turnSpdCmd = 0

class QBPPlanning:
    """Graph-search path planning functions for the QBot Platform.

    Loads a warehouse graph exported as JSON ([nodes, edges]) and plans
    paths between node IDs with a family of best-first search planners.
    All planners share one search loop; they differ only in the priority
    f(n) they use and in whether edges cost their length or count as one
    hop each.

    Node poses and waypoints are [x, y] in meters in the map frame.

    Attributes
    ----------
    nodes : dict[int, ndarray]
        Node ID -> [x, y] position (m).
    edges : dict[int, dict]
        Edge ID -> {"a", "b", "len", "waypoints"}, where waypoints is a
        2 x M array of intermediate points ordered from node a to node b.
    adjacency : dict[int, list[tuple[int, int, float]]]
        Node ID -> list of (neighbor ID, edge ID, edge length) tuples.
    """
    def __init__(self):
        self.nodes = {}
        self.edges = {}
        self.adjacency = {}

    # ----------------------------------------------------------------------
    # Loading
    # ----------------------------------------------------------------------
    def load_graph(self, path):
        """Read the [nodes, edges] graph JSON and build lookup tables keyed
        by ID. The tables are stored on the object and also returned.

        Parameters
        ----------
        path : str
            Path to the graph JSON file.

        Returns
        -------
        tuple[dict, dict, dict] : (nodes, edges, adjacency)
            See the class attributes for the structure of each table.
        """
        with open(path) as f:
            nodesRaw, edgesRaw = json.load(f)

        nodes = {n["id"]: np.array(n["pose"], dtype=float).reshape(2) for n in nodesRaw}
        edges = {}
        adjacency = {nid: [] for nid in nodes}
        for e in edgesRaw:
            a, b, w = e["nodeA"], e["nodeB"], float(e["len"])
            edges[e["id"]] = {"a": a, "b": b, "len": w,
                                "waypoints": np.array(e["waypoints"], dtype=float)}
            adjacency[a].append((b, e["id"], w))    # undirected: add both ways
            adjacency[b].append((a, e["id"], w))

        self.nodes, self.edges, self.adjacency = nodes, edges, adjacency
        return nodes, edges, adjacency

    # ----------------------------------------------------------------------
    # Heuristics
    # ----------------------------------------------------------------------
    def euclidean(self, n, goal):
        """Euclidean (straight-line) distance (m) from node n to the goal node.
        """
        # Complete this function to calculate the Euclidean distance from 
        # node n to the goal node. 
        return 0

    def zero(self, n, goal):
        """Zero heuristic, which reduces A* to Dijkstra or breadth-first."""
        return 0.0

    # ----------------------------------------------------------------------
    # Generic best-first search
    # ----------------------------------------------------------------------
    def best_first_search(self, startId, goalId, gWeight=1.0, hWeight=1.0,
                            heuristic=None, unitCost=False):
        """Best-first search from startId to goalId on the loaded graph,
        using the priority f(n) = gWeight*g(n) + hWeight*h(n).

        Parameters
        ----------
        startId : int
            Start node ID.
        goalId : int
            Goal node ID.
        gWeight : float
            Weight on the cost-to-come g(n).
        hWeight : float
            Weight on the heuristic h(n).
        heuristic : callable, optional
            Function h(n, goal) -> float. Defaults to self.euclidean.
        unitCost : bool
            If True, every edge costs 1 so g(n) counts hops; otherwise
            edges cost their length in meters.

        Returns
        -------
        tuple[list, list, float, dict] : (nodePath, edgePath, cost, stats)
            nodePath : list[int] or None
                Node IDs from start to goal, or None if unreachable.
            edgePath : list[int] or None
                Edge IDs traversed, one fewer than nodePath.
            cost : float
                Path cost in meters, or in hops when unitCost is True.
                math.inf if unreachable.
            stats : dict
                "expanded" (number of nodes expanded) and
                "expansion_order" (list of node IDs in expansion order).
        """
        if heuristic is None:
            heuristic = self.euclidean

        tie = itertools.count()                     # breaks ties in f without comparing nodes
        g = {startId: 0.0}
        cameFrom = {startId: None}                  # nid -> (parent nid, edge id)
        closed = set()
        openHeap = [(hWeight * heuristic(startId, goalId), next(tie), startId)]
        expanded = []

        while openHeap:
            # Complete the code below
            # ======================= Step 4 =======================
            # remove node u with the lowest f from the open set
            # skip u if it is already in the closed set (stale heap entry)
            # otherwise, add it to the closed set and the expanded list
            _, _, u = None, None, None

            # ======================= Step 5 =======================
            # if (u is the goal node)
                # -------------------- 5a --------------------
                # nodePath, edgePath =

                # -------------------- 5b --------------------
            #   # build the path from goal to start

                # -------------------- 5c --------------------
            #   # reverse both lists to go from start to goal

            #   # -------------------- 5d --------------------
                # return None, None, None, {"expanded": len(expanded),
            #                             "expansion_order": expanded}

            # ======================= Step 6 =======================
            # for v, eid, length in self.adjacency[u]:
                # -------------------- 6a --------------------
                # check if v is in the closed set

                # -------------------- 6b --------------------
                # gNew = g[u] + (1.0 if unitCost else length)   # BFS counts hops, others count meters

                # -------------------- 6c --------------------
                # if (cost to get to v through u is lower than 
                #       current lowest cost to get to v found so far):
                    #---------- i -----------
                #   # update lowest cost to v

                    #---------- ii ----------
                    # set u as the parent node for the lowest cost to v

                    #---------- iii ----------
                    # compute the f for v

                    #---------- iv -----------
                #   # push an entry for v onto openHeap
            # ======================================================

        return None, None, math.inf, {"expanded": len(expanded),
                                        "expansion_order": expanded}

    # ----------------------------------------------------------------------
    # Planner function wrappers
    # ----------------------------------------------------------------------
    # Complete the function wrappers below by passing in the appropriate 
    # arguments to best_first_search

    def bfs(self, startId, goalId):
        """Breadth-first search"""
        return self.best_first_search(startId, goalId)

    def dijkstra(self, startId, goalId):
        """Dijkstra's algorithm"""
        return self.best_first_search(startId, goalId)

    def astar(self, startId, goalId):
        """A* search"""
        return self.best_first_search(startId, goalId)

    def weighted_astar(self, startId, goalId, w):
        """Weighted A* search"""
        return self.best_first_search(startId, goalId)

    def greedy(self, startId, goalId):
        """Greedy best-first search"""
        return self.best_first_search(startId, goalId)

    # ----------------------------------------------------------------------
    # Measuring and following a path
    # ----------------------------------------------------------------------
    def path_length(self, edgePath):
        """Driven length of a path in meters, whatever cost the planner
        optimized. Returns math.inf if edgePath is None."""
        if edgePath is None:
            return math.inf
        return sum(self.edges[eid]["len"] for eid in edgePath)

    def path_to_waypoints(self, nodePath, edgePath):
        """Stitch node positions and edge waypoints into one 2 x N array
        from start to goal, reversing edges traversed from node b to node a.

        Note that select_wp() in QBPPositionControl expects an N x 2 array,
        so pass the transpose of this result to it.
        """
        pts = [self.nodes[nodePath[0]].reshape(2, 1)]
        for u, eid in zip(nodePath[:-1], edgePath):
            e = self.edges[eid]
            wp = e["waypoints"] if e["a"] == u else e["waypoints"][:, ::-1]
            v = e["b"] if e["a"] == u else e["a"]
            pts += [wp, self.nodes[v].reshape(2, 1)]
        return np.hstack(pts)

    # ----------------------------------------------------------------------
    # Exporting and loading waypoint files
    # ----------------------------------------------------------------------
    def export_waypoints(self, filepath, waypoints):
        """Write a stitched 2 x N waypoint array to JSON as a list of [x, y]
        pairs, in meters in the map frame, one waypoint per line:
            [
                [0.6, -0.3],
                [0.61, -0.3],
                ...
            ]
        json.load returns a list of [x, y] lists; load_waypoints() returns
        the 2 x N numpy array instead.
        """
        lines = [f"  [{round(float(x), 4)}, {round(float(y), 4)}]"
                    for x, y in zip(waypoints[0], waypoints[1])]
        with open(filepath, "w") as f:
            f.write("[\n" + ",\n".join(lines) + "\n]\n")

    def load_waypoints(self, filepath):
        """Read a file written by export_waypoints() and return a 2 x N
        numpy array."""
        with open(filepath) as f:
            return np.array(json.load(f), dtype=float).reshape(-1, 2).T