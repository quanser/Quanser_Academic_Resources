'''
basic_io_pos_mode.py
This script demonstrates how to use the basic I/O mode of the QArm_Research to control
    the joint positions of the robot arm. The script initializes the QArm_Research, 
    The joint positions can be set to move the robot arm to desired angles.

NOTE: The QArm_Research stream interface is compiled using Position Joint mode via HIL Advanced settings. 
'''

# region: Python level imports
from datetime import time
import cv2 
import numpy as np
import subprocess
import time
import threading
# endregion 

# region: Quanser library imports
from pal.products.qarm_research import QArm_Research,QArm_Research_RealSense
# from pal.products.qbot_platform import QBotPlatformDriver
from pal.utilities.scope import Scope
# endregion


# region: QArm_Research initialization
# this runs the qbot_platform_driver_physical.rt file for you automatically
subprocess.run(['quarc_run', '-q', '-Q', '-t', 'tcpip://localhost:17000', '*.rt-linux_qcar2', '-d', '/tmp'])
subprocess.run(['quarc_run', '-r', '-t', 'tcpip://localhost:17000', 'QArm_Research_Stream_Interface.rt-linux_qcar2', '-d', '/tmp'])
time.sleep(3)
print('Stream Interface running')
time.sleep(5)


OPERATING_MODE = 0 # Sets the operating mode of the QArm_Research stream interface for receive position commands   
SIM_TIME = 120 # will run for this amount of seconds
MAX_JOINT_VELOCITY = 0.5 # maximum joint velocity in rad/s
MAX_JOINT_ACCELERATION = 0.5 # maximum joint acceleration in rad/s^2
global inMotion , commads
commads = []
inMotion = False

# endregion

# region: Main Loop


def take_user_input_joint_space():
    """Use this method to take a user input for joint commands. Note that this method pauses execution until it returns. This is elegantly useful with the Position Mode on the QArm, which uses low level trajectory generation."""

    try:
        stringCmd = input("Define joint positions (in degrees): joint1,joint2,joint3,joint4,joint5,joint6 \nAll joints are floats. Press Ctrl+C to exit)\n")
        
        stringCmd = [x.strip() for x in stringCmd.split(',')]
        result = np.array([float(stringCmd[i]) for i in range(len(stringCmd))])
        result[0:6] = result[0:6] * np.pi/180 # convert back to radians
        return result
    
    except KeyboardInterrupt:
        print("\nOperation canceled by user. Exiting gracefully...")
        exit(0)

    except Exception as e:
        print("Invalid entry. Going HOME instead. Please try again.")
        result = np.array([0, np.pi/2, -np.pi/2, np.pi, np.pi/2, 0])
    
        return result

def qarm_research_send_joint_positions():
    """Send the desired joint positions to the QArm_Research."""
    
    measured_positions_degrees = qarmResearch.joint_positions_measured * 180 / np.pi
    print(
        "Measured Joint Positions: "
        f"{np.array2string(measured_positions_degrees, precision=3, floatmode='maxprec')} degrees"
    )
    global inMotion, commands

    if not inMotion:
        commands = take_user_input_joint_space()
        qarmResearch.move_joint_positions(commands, joint_velocity=MAX_JOINT_VELOCITY, joint_acceleration=MAX_JOINT_ACCELERATION)
        inMotion = True
    else:
        error = np.linalg.norm(qarmResearch.joint_positions_measured - commands)
        if error < 0.01:
            print("Target joint positions reached.")
            inMotion = False

    qarmResearch.read_write_std()

def qarm_research_read_camera(qarmResearchRealSense):
    """Read the camera data from the QArm_Research RealSense camera."""
    
    qarmResearchRealSense.read_RGB()
    # qarmResearchRealSense.read_depth()
    cv2.imshow("Color Image", qarmResearchRealSense.imageBufferRGB)
    # cv2.imshow("Depth Image", qarmResearchRealSense.imageBufferDepth)

def elapsed_time(startTime):
    """Calculate the elapsed time since the start of the program."""
    return time.time() - startTime

try:
    # Section A - Initialization
    # Instantiate connection to the QArm_Research driver
    qarmResearch = QArm_Research()
    qarmResearch.qarm_research_operating_mode = OPERATING_MODE
    # qarmResearchRealSense = QArm_Research_RealSense()
    # command_thread = threading.Thread(target=qarm_research_send_joint_positions)
    # camera_thread = threading.Thread(target=qarm_research_read_camera, args=(qarmResearchRealSense))
    startTime = time.time()

    # Threads are started to allow for simultaneous sending of joint positions and reading of camera data
    # command_thread.start()
    # camera_thread.start()

    # Join the threads to ensure they complete before exiting the program
    # command_thread.join()
    # camera_thread.join()
    while elapsed_time(startTime) < SIM_TIME:
        qarm_research_send_joint_positions()
        # qarmResearchRealSense.read_RGB()
        # cv2.imshow("Color Image", qarmResearchRealSense.imageBufferRGB)
        # cv2.waitKey(1)
        pass



except KeyboardInterrupt:
    print("KeyboardInterrupt detected. Exiting...")

finally:
    print("Example Ended. Exiting...")
    qarmResearch.terminate()
    # qarmResearchRealSense.terminate()
    subprocess.run(['quarc_run', '-q', '-Q', '-t', 'tcpip://localhost:17000', 'QArm_Research_Stream_Interface.rt-linux_qcar2', '-d', '/tmp'])
