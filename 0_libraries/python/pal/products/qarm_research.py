"""QArm_Research: Classes to simplify interactions with the QArm_Research.

This module provides a set of API classes and tools to facilitate working with
the QArm_Research. It is designed to make it easy to set up and read
data from various QArm_Research sensors and components, as well as perform basic
input/output operations. 
"""

# import sys
from hashlib import new
import os
import platform
import numpy as np
# from quanser.hardware import HIL, HILError, MAX_STRING_LENGTH, Clock
# from quanser.hardware.enumerations import BufferOverflowMode
from quanser.common import Timeout
from pal.utilities.stream import BasicStream
from pal.utilities.vision import Camera3D

IS_PHYSICAL_QARM_RESEARCH = (('nvidia' == os.getlogin())
                            and ('aarch64' == platform.machine()))
"""A boolean constant indicating if the current device is 
a physical QArm_Research.

This constant is set to True if both the following conditions are met:
1. The current user's login name is 'nvidia'.
2. The underlying system's hardware architecture is 'aarch64'.

It's intended to be used for configuring execution as needed depending on if
the executing platform is a physical and virtual QArm_Research.
"""

class QArm_Research():

    def __init__(self, ip_address="localhost", driverPort=18888):
        """Initializes the QArm_Research class.
        Args:
            ip_address (str, optional): The IP address of the QArm_Research. Defaults to "localhost".
            driverPort (int, optional): The port for the driver. Defaults to 18888.
        """

        # Stream uri for the QArm_Research server.
        self.uri = f"tcpip://{ip_address}:{driverPort}"
        print(f"Connecting to QArm_Research server at {self.uri}...")

        self._timeout = Timeout(seconds=0, nanoseconds=1000) #1000000

        # Stream communication with the QArm_Research server.
        NUM_RECEIVE_ELEMENTS = 75
        self._handle = BasicStream(self.uri, agent="C",
                                   receiveBuffer=np.zeros((NUM_RECEIVE_ELEMENTS),
                                                           dtype=np.float64),
                                    sendBufferSize=47*12,
                                    recvBufferSize=NUM_RECEIVE_ELEMENTS*12,
                                    nonBlocking=True)

        # Confirm connection to the QArm_Research server.
        self.HOME_POSITION = np.array([0, np.pi/2, -np.pi/2, np.pi, np.pi/2, 0]) # rad

        # Initialize the QArm_Research write variables.
        NUM_SEND_ELEMENTS = 47
        self.qarm_research_operating_mode = 0
        self.joint_position_commands = np.array([0, 0, 0, 0, 0, 0]) # rad
        self.joint_velocity_commands = np.array([0, 0, 0, 0, 0, 0]) # rad/s
        self.task_space_commands = np.array([0, 0, 0, 0, 0, 0]) # m, rad
        self.task_space_velocity_commands = np.array([0, 0, 0, 0, 0, 0]) # m/s, rad/s
        self.joint_current_commands = np.array([0, 0, 0, 0, 0, 0]) # A
        self.gripper_position_command = np.array([0]) # %
        self.gripper_current_command = np.array([0]) # A
        self.max_joint_velocity = np.array([0]) # rad/s
        self.max_joint_acceleration = np.array([0]) # rad/s^2
        self.rgb_base = np.array([0, 0, 0])
        self.rgb_wrist = np.array([0, 0, 0])
        self.base_collision_box_size = np.array([0, 0, 0]) #m   
        self.gripper_offset = np.array([0]) # m
        self.e_stop = 0 
        self._send_packet = np.zeros((NUM_SEND_ELEMENTS), dtype=np.float64)
        

        # Initialize the QArm_Research read variables.
        # Receive packet layout (75 doubles):
        #   [0:6]   measured joint currents (A)
        #   [6]     measured gripper current (A)
        #   [7:13]  measured joint angles, DH (rad)
        #   [13:19] measured joint velocities, DH (rad/s)
        #   [19:25] profile adjusted joint velocity command (rad/s)
        #   [25]    measured gripper position (0-1)
        #   [26]    flange button
        #   [27:30] end effector XYZ position P06 (m)
        #   [30:33] end effector yaw, pitch, roll (rad)
        #   [33:42] end effector rotation matrix R06, column-major U(:)
        #   [42:45] end effector linear velocity V06 (m/s)
        #   [45:48] end effector angular velocity W06 (rad/s)
        #   [48:54] joint position error
        #   [54:60] end effector pose error
        #   [60:66] joint velocity error
        #   [66:72] end effector pose velocity error
        #   [72]    collision detected (bool)
        #   [73]    loop back time (s)
        #   [74]    server time (s)
        self.joint_currents_measured = np.zeros(6) # A
        self.gripper_current_measured = 0.0 # A
        self.joint_positions_measured = np.zeros(6) # rad
        self.joint_velocities_measured = np.zeros(6) # rad/s
        self.joint_velocity_commands_profiled = np.zeros(6) # rad/s
        self.gripper_position_measured = 0.0 # 0-1
        self.flange_button = 0
        self.task_space_linear_positions_measured = np.zeros(3) # m
        self.task_space_angular_positions_measured = np.zeros(3) # yaw, pitch, roll (rad)
        self.task_space_rotation_matrix_measured = np.eye(3) # R06
        self.task_space_linear_velocities_measured = np.zeros(3) # m/s
        self.task_space_angular_velocities_measured = np.zeros(3) # rad/s
        self.joint_position_error = np.zeros(6)
        self.task_space_pose_error = np.zeros(6)
        self.joint_velocity_error = np.zeros(6)
        self.task_space_velocity_error = np.zeros(6)
        self.collision_detected = 0
        self.loop_back_time = 0 # s
        self.server_time = 0 # s
        self._receive_packet = np.zeros((NUM_RECEIVE_ELEMENTS), dtype=np.float64)

        # check status of the QArm_Research connection
        self.status_check("Checking QArm_Research connection...", iterations=20)

    def status_check(self, message, iterations=10):
        # blocking method to establish connection to the server stream.
        self._timeout = Timeout(seconds=0, nanoseconds=1000) #1000000
        counter = 0
        if not self._handle.connected:
            print(f"{message} Attempting to connect to the QArm_Research server...")
            while not self._handle.connected:
                self._handle.checkConnection(timeout=self._timeout)
                counter += 1
                print(f"{message} Attempt {counter}/{iterations}")
                if self._handle.connected:
                    print("Successfully connected to the QArm_Research server.")
                    self.valid = True
                    break
                elif counter >= iterations:
                    print("Failed to connect to the QArm_Research server.")
                    self.valid = False
                    break
        else:
            print("Already connected to the QArm_Research server.")
            self.valid = True

            # once you connect, self._handle.connected goes True, and you
            # leave this loop

    def move_joint_positions(self, joint_positions = np.array([0,0,0,0,0,0]), joint_velocity = np.array([3.11]),joint_acceleration = np.array([3.11]),verbose = False):
        """Moves the QArm_Research to the specified joint positions.

        Args:
            joint_positions (list): A list of joint positions to move to.
            joint_velocity (list): A list of joint velocities for the movement.
            joint_acceleration (list): A list of joint accelerations for the movement.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(joint_positions) != 6:
            raise ValueError("joint_positions must be a list of 6 values.")
        else:
            # Safe reset to send QArm_Research to home position if joint_positions is all zeros
            if np.linalg.norm(joint_positions) == 0:
                joint_positions = self.HOME_POSITION

            self.joint_position_commands = joint_positions
            self.max_joint_velocity = joint_velocity
            self.max_joint_acceleration = joint_acceleration

            if verbose:
                command = print(f"MOVE_JOINTS {','.join(map(str, joint_positions))}")

    def move_task_space(self, task_space_positions = np.array([0,0,0,0,0,0]), max_joint_velocity = np.array([3.11]), max_joint_acceleration = np.array([3.11]),verbose = False):
        """Moves the QArm_Research to the specified task space positions.

        Args:
            task_space_positions (list): A list of task space positions to move to.
            max_joint_velocity (list): A list of maximum joint velocities for the movement.
            max_joint_acceleration (list): A list of maximum joint accelerations for the movement.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(task_space_positions) != 6:
            raise ValueError("task_space_positions must be a list of 6 values.")
        else:
            self.task_space_commands = task_space_positions
            self.max_joint_velocity = max_joint_velocity
            self.max_joint_acceleration = max_joint_acceleration
            # Send command to move task space
            if verbose:
                command = print(f"MOVE_TASK_SPACE {','.join(map(str, task_space_positions))}")

    def move_gripper(self, gripper_position = 0, gripper_current = 0.04,verbose = False):
        """Moves the QArm_Research gripper to the specified position and current.

        Args:
            gripper_position (float): The desired gripper position.
            gripper_current (float): The desired gripper current.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        else:
            self.gripper_position_command = gripper_position
            self.gripper_current_command = gripper_current
            # Send command to move gripper
            if verbose:
                command = print(f"MOVE_GRIPPER {gripper_position},{gripper_current}")

    def move_joint_velocities(self, joint_velocities = np.array([0,0,0,0,0,0]),max_joint_velocity = np.array([0.31]), max_joint_acceleration = np.array([0.31]),verbose = False):
        """Moves the QArm_Research joints at the specified velocities.
        Args:
            joint_velocities (list): A list of joint velocities to move at.
            max_joint_velocity (list): A list of maximum joint velocities for the movement.
            max_joint_acceleration (list): A list of maximum joint accelerations for the movement.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(joint_velocities) != 6:
            raise ValueError("joint_velocities must be a list of 6 values.")
        elif len(max_joint_velocity) != 1 or len(max_joint_acceleration) != 1:
            raise ValueError("max_joint_velocity and max_joint_acceleration must be lists of 1 value.")
        else:
            self.joint_velocity_commands = joint_velocities
            self.max_joint_velocity = max_joint_velocity
            self.max_joint_acceleration = max_joint_acceleration
            # Send command to move joints at specified velocities
            if verbose:
                command = print(f"MOVE_JOINT_VELOCITIES {','.join(map(str, joint_velocities))}")

    def move_task_space_velocities(self, task_space_velocities = np.array([0,0,0,0,0,0]),max_joint_velocity = np.array([0.31]), max_joint_acceleration = np.array([0.31]),verbose = False):
        """Moves the QArm_Research in task space at the specified velocities.
        Args:
            task_space_velocities (list): A list of task space velocities to move at.
            max_joint_velocity (list): A list of maximum joint velocities for the movement.
            max_joint_acceleration (list): A list of maximum joint accelerations for the movement.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(task_space_velocities) != 6:
            raise ValueError("task_space_velocities must be a list of 6 values.")
        elif len(max_joint_velocity) != 1 or len(max_joint_acceleration) != 1:
            raise ValueError("max_joint_velocity and max_joint_acceleration must be lists of 1 value.")
        else:
            self.task_space_velocity_commands = task_space_velocities
            self.max_joint_velocity = max_joint_velocity
            self.max_joint_acceleration = max_joint_acceleration
            # Send command to move in task space at specified velocities
            if verbose:
                command = print(f"MOVE_TASK_SPACE_VELOCITIES {','.join(map(str, task_space_velocities))}")

    def move_joint_currents(self, joint_currents = np.array([0,0,0,0,0,0]),max_joint_velocity = np.array([0.31]),max_joint_acceleration = np.array([0.31]),verbose = False):
        """Moves the QArm_Research joints with the specified currents.
        Args:
            joint_currents (list): A list of joint currents to apply.
            max_joint_velocity (list): A list of maximum joint velocities for the movement.
            max_joint_acceleration (list): A list of maximum joint accelerations for the movement.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(joint_currents) != 6:
            raise ValueError("joint_currents must be a list of 6 values.")
        elif len(max_joint_velocity) != 1 or len(max_joint_acceleration) != 1:
            raise ValueError("max_joint_velocity and max_joint_acceleration must be lists of 1 value.")
        else:
            self.joint_current_commands = joint_currents
            self.max_joint_velocity = max_joint_velocity
            self.max_joint_acceleration = max_joint_acceleration
            # Send command to move joints with specified currents
            if verbose:
                command = print(f"MOVE_JOINT_CURRENTS {','.join(map(str, joint_currents))}")

    def set_gripper_offset(self, gripper_offset = 0,verbose = False):
        """Sets the gripper offset for the QArm_Research.

        Args:
            gripper_offset (float): The desired gripper offset.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        else:
            self.gripper_offset = gripper_offset
            # Send command to move gripper offset
            if verbose:
                command = print(f"MOVE_GRIPPER_OFFSET {gripper_offset}")

    def set_collision_box(self, base_collision_box_size = np.array([0,0,0]),verbose = False):
        """Sets the collision box size for the QArm_Research.

        Args:
            base_collision_box_size (list): A list of collision box sizes for the base.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(base_collision_box_size) != 3:
            raise ValueError("base_collision_box_size must be a list of 3 values.")
        else:
            self.base_collision_box_size = base_collision_box_size
            # Send command to set collision box size
            if verbose:
                command = print(f"SET_COLLISION_BOX {','.join(map(str, base_collision_box_size))}")

    def set_operating_mode(self, operating_mode = 0,verbose = False):
        """Sets the operating mode for the QArm_Research.
            The QArm Driver has 4 possible operating modes:
            0   joint angle
            1   end-effector position
            2   joint speed
            3   end-effector speed

        Args:
            operating_mode (int): The desired operating mode.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        else:
            self.qarm_research_operating_mode = operating_mode
            # Send command to set operating mode
            if verbose:
                command = print(f"SET_OPERATING_MODE {operating_mode}")
      
    def emergency_stop(self, verbose = False):
        """Triggers an emergency stop for the QArm_Research."""
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        else:
            self.e_stop = 1
            # Send command to trigger emergency stop
            if verbose:
                command = print("EMERGENCY_STOP")  

    def write_rgb(self, rgb_wrist = np.array([0,0,0]), rgb_base = np.array([0,0,0]),verbose = False):
        """Sets the RGB values for the wrist and base of the QArm_Research.

        Args:
            rgb_wrist (list): A list of RGB values for the wrist.
            rgb_base (list): A list of RGB values for the base.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        elif len(rgb_wrist) != 3 or len(rgb_base) != 3:
            raise ValueError("rgb_wrist and rgb_base must be lists of 3 values.")
        else:
            self.rgb_wrist = rgb_wrist
            self.rgb_base = rgb_base
            # Send command to set RGB values
            if verbose:
                command = print(f"SET_RGB {','.join(map(str, rgb_wrist))},{','.join(map(str, rgb_base))}")

    def read_write_std(self):
        """Exchanges one packet with the QArm_Research stream interface.

        Reads every packet the driver has sent since the last call and keeps
        only the newest, then sends the current commands once. Nothing is sent
        when no new packet arrived, so Python never sends faster than the
        driver's sample rate. The driver reads one packet per sample, so
        sending faster would queue commands and the arm would act on old ones.

        Returns:
            bool: True if a new packet was received and commands were sent.
        """
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        if self._handle.receiveLatest() <= 0:
            return False

        self._receive_packet = self._handle.receiveBuffer
        p = self._receive_packet
        self.joint_currents_measured = p[0:6].copy()
        self.gripper_current_measured = p[6]
        self.joint_positions_measured = p[7:13].copy()
        self.joint_velocities_measured = p[13:19].copy()
        self.joint_velocity_commands_profiled = p[19:25].copy()
        self.gripper_position_measured = p[25]
        self.flange_button = p[26]
        self.task_space_linear_positions_measured = p[27:30].copy()
        self.task_space_angular_positions_measured = p[30:33].copy()
        # Simulink U(:) flattens the 3x3 matrix column-major
        self.task_space_rotation_matrix_measured = p[33:42].reshape((3, 3), order='F')
        self.task_space_linear_velocities_measured = p[42:45].copy()
        self.task_space_angular_velocities_measured = p[45:48].copy()
        self.joint_position_error = p[48:54].copy()
        self.task_space_pose_error = p[54:60].copy()
        self.joint_velocity_error = p[60:66].copy()
        self.task_space_velocity_error = p[66:72].copy()
        self.collision_detected = p[72]
        self.loop_back_time = p[73]
        self.server_time = p[74]

        # Prepare the send packet with the current commands
        # Each field is written through np.ravel into a slice, so both plain
        # scalars and 1-element arrays (e.g. np.array([3.11])) are accepted.
        # Assigning a 1-element array to a single index fails on NumPy 2.
        fields = (
            (0, 1, self.qarm_research_operating_mode),
            (1, 7, self.joint_position_commands),
            (7, 13, self.task_space_commands),
            (13, 19, self.joint_velocity_commands),
            (19, 25, self.task_space_velocity_commands),
            (25, 31, self.joint_current_commands),
            (31, 32, self.gripper_position_command),
            (32, 33, self.gripper_current_command),
            (33, 34, self.e_stop),
            (34, 37, self.rgb_wrist),
            (37, 40, self.rgb_base),
            (40, 41, self.max_joint_velocity),
            (41, 42, self.max_joint_acceleration),
            (42, 43, self.gripper_offset),
            (43, 46, self.base_collision_box_size),
            (46, 47, self.server_time),
        )
        for start, stop, value in fields:
            self._send_packet[start:stop] = np.ravel(value)

        self._handle.send(self._send_packet)
        return True




    def terminate(self):
        """Terminates the connection to the QArm_Research."""
        if not self.valid:
            raise RuntimeError("QArm_Research is not connected.")

        self._handle.terminate()

class QArm_Research_RealSense(Camera3D):
    """A class to interface with the QArm_Research's 3D camera.

    This class extends the Camera3D class to provide specific functionality for
    interacting with the QArm_Research's 3D camera. It allows for capturing depth
    and RGB images, as well as configuring camera settings.
    """
    def __init__(
        self,
        mode='RGB&DEPTH',
        frameWidthRGB=640,
        frameHeightRGB=480,
        frameRateRGB=30.0,
        frameWidthDepth=640,
        frameHeightDepth=480,
        frameRateDepth=30.0,
        frameWidthIR=640,
        frameHeightIR=480,
        frameRateIR=30.0,
        readMode=0,
        video3dPort = 18906,
        focalLengthRGB=np.array([[None], [None]], dtype=np.float64),
        principlePointRGB=np.array([[None], [None]], dtype=np.float64),
        skewRGB=None,
        positionRGB=np.array([[None], [None], [None]], dtype=np.float64),
        orientationRGB=np.array([[None, None, None], [None, None, None],
                                    [None, None, None]], dtype=np.float64),
        focalLengthDepth=np.array([[None], [None]], dtype=np.float64),
        principlePointDepth=np.array([[None], [None]], dtype=np.float64),
        skewDepth=None,
        positionDepth=np.array([[None], [None], [None]], dtype=np.float64),
        orientationDepth=np.array([[None, None, None], [None, None, None],
                                    [None, None, None]], dtype=np.float64)
    ):

        if IS_PHYSICAL_QARM_RESEARCH:
            deviceId = '0'
        else:
            deviceId = "0@tcpip://localhost:" + str(video3dPort)
            frameWidthRGB = 640
            frameHeightRGB = 480
            frameRateRGB = 30
            frameWidthDepth = 640
            frameHeightDepth = 480
            frameRateDepth = 30

        super().__init__(
            mode,
            frameWidthRGB,
            frameHeightRGB,
            frameRateRGB,
            frameWidthDepth,
            frameHeightDepth,
            frameRateDepth,
            frameWidthIR,
            frameHeightIR,
            frameRateIR,
            deviceId,
            readMode,
            focalLengthRGB,
            principlePointRGB,
            skewRGB,
            positionRGB,
            orientationRGB,
            focalLengthDepth,
            principlePointDepth,
            skewDepth,
            positionDepth,
            orientationDepth
        )
