#-----------------------------------------------------------------------------#
#--------------------Skills Progression 2 - Surveying ------------------------#
#-----------------------------------------------------------------------------#
#------------------------ Lab 3 - Path Navigation ----------------------------#
#-----------------------------------------------------------------------------#


# region: Python level imports
from pal.products.qbot_platform import QBotPlatformDriver,Keyboard,\
                                            QBotPlatformLidar
from hal.content.qbot_platform_functions import QBPRanging, QBPMovement, \
                                                QBPLocalization,QBPFusion, \
                                                QBPPositionControl
from quanser.hardware import HILError
from pal.utilities.probe import Probe
import time
import numpy as np
import subprocess
import sys 
import os
from pal.utilities.math import Calculus
from qlabs_setup import setup
# endregion

# region: Experiment constants
# Section A - Setup
setup(locationQBotP=[0.0, 0.0, 0.0], rotationQBotP=[0, 0, 0], verbose=True)
time.sleep(2)
ipHost, ipDriver = 'localhost', 'localhost'
commands, arm, noKill, endFlag = np.zeros((2), dtype = np.float64), 0, True, False
frameRate, sampleTime = 60.0, 1/60.0
counterLidar = 0
forSpdCmd, turnSpdCmd = 0, 0
fwdAccel, fwdSpeedFused = 0, 0
gyroRate, turnSpdOdom, turnSpdFused = 0, 0, 0
poseFused = np.array([0,0,0])
waypoints = np.array([[0, 0],
                      [0.2, 0],
                      [0.8, -0.8],
                      [-0.3, -0.9],
                      [-0.9, 0.2],
                      [0.4, 0.9]])
prevWaypoint, currWaypoint = waypoints[0,:], waypoints[1,:]
dt, prevTimeHIL = sampleTime, 0
pursuitPt = np.array([0,0])
#endregion

startTime = time.time()
def elapsed_time():
    return time.time() - startTime
timeHIL, prevTimeHIL = elapsed_time(), elapsed_time() - 0.017

time.sleep(2.0) # wait for all processes to initialize

def init_generator(gen):
    # function for initializing generator and calling next
    next(gen)
    return gen

try:
    # Section B - Initialization
    myQBot = QBotPlatformDriver(mode=1, ip=ipDriver)
    lidar = QBotPlatformLidar()
    keyboard = Keyboard()
    ranging = QBPRanging()
    movement = QBPMovement()
    localization = QBPLocalization(resolution=10)
    fusion = QBPFusion()
    posControl = QBPPositionControl() 
    probe = Probe(ip = ipHost)

    # region: Scope setup
    probe.add_xy_scope(numSignals=4, name='Estimated Pose XY')

    subprocess.Popen(
        [sys.executable, 
        os.path.join(os.path.dirname(__file__), 'observer.py')],
        cwd=os.path.dirname(__file__))
    #endregion

    refCollected = False

    # Initialize generators for state estimation
    fwdSpeedComplementaryFilter = init_generator(fusion.complementary_filter(sampleTime))
    gyroDifferentiator = init_generator(Calculus().differentiator(sampleTime))
    turnSpdComplementaryFilter = init_generator(fusion.complementary_filter(sampleTime))
    poseComplementaryFilter = init_generator(fusion.complementary_filter(sampleTime))

    # Initialize generator for waypoint navigation with threshold parameter
    waypointNavigator = init_generator(posControl.select_wp(0.15))

    # Initialize generator for sequential steering with parameters (dt, headingThreshold, fwdSpd, turnSpd)
    sequentialSteer = init_generator(posControl.sequential_steer(sampleTime, np.pi/10, 0.25, 0.3))

    # Initialize generator for simultaneous steering with parameters (dt, fwdKp, fwdKd, turnKp, turnKd)
    simultaneousSteer = init_generator(posControl.simultaneous_steer(sampleTime, 0.8, 0.2, 1.0, 0.1))

    # Initialize generator for pure pursuit steering with parameters (dt, turnKp, turnKd, lookahead)
    pursuitSteer = init_generator(posControl.pursuit_steer(sampleTime, 1.0, 0.0, 0.15))

    # Initialize generator for custom steering with parameters (dt, ...) # modify parameters as needed
    customSteer = init_generator(posControl.custom_steer(sampleTime))

    startTime = time.time()
    time.sleep(0.5)

    # region: Main loop
    prevTimeHIL = elapsed_time()
    while noKill and not endFlag:

        if not probe.connected:
            probe.check_connection()

        if probe.connected:

            # Keyboard Driver
            newkeyboard = keyboard.read()
            if newkeyboard:
                arm = keyboard.k_space
                goToWaypoint = keyboard.k_7
                keyboardCmd = keyboard.bodyCmd
                if keyboard.k_u:
                    noKill = False

            if not goToWaypoint: 
                # Get robot speed command from keyboard 
                forSpdCmd, turnSpdCmd = keyboardCmd[0], keyboardCmd[1]

            commands = np.array([forSpdCmd, turnSpdCmd], 
                                    dtype = np.float64) # robot spd command

            # Write commands to QBot Hardware
            newHIL = myQBot.read_write_std(timestamp = time.time() - startTime,
                                            arm = arm,
                                            commands = commands, 
                                            userLED=False)
            if newHIL:
                dt = elapsed_time()-prevTimeHIL
                prevTimeHIL = elapsed_time()
                newLidar    = lidar.read()
                accelerometer = myQBot.accelerometer
                gyro = myQBot.gyroscope

                fwdSpdOdom, turnSpdOdom = movement.diff_drive_forward_velocity_kinematics(myQBot.wheelSpeeds[0], 
                                                                                          myQBot.wheelSpeeds[1])

                # Section C - State Estimation

                # Estimate forward speed
                fwdAccel = 0

                #The fused estimate is calculated using the values ((rate, correction, Kp, Ki))
                fwdSpdFused = fwdSpeedComplementaryFilter.send((fwdAccel, fwdSpdOdom, 0.5, 0.0))

                # Estimate turn speed
                gyroRate = gyroDifferentiator.send(gyro[2]) # rate of z gyro
                turnSpdFused = turnSpdComplementaryFilter.send((gyroRate, turnSpdOdom, 0.0, 0.0))

                # Calculate speeds in X and Y directions
                theta = poseFused[2]
                xSpeed, ySpeed = fwdSpdFused*np.cos(theta), fwdSpdFused*np.sin(theta)

                # Estimate pose
                poseFused = poseComplementaryFilter.send((np.array([xSpeed,ySpeed,turnSpdFused]), 
                                                           localization.pose, 
                                                           np.array([0.0, 0.0, 0.0]), 
                                                           np.array([0.0, 0.0, 0.0])))

                # Section D - Waypoint Navigation and Steering

                currWaypoint, prevWaypoint = waypointNavigator.send((poseFused, waypoints))
                # forSpdCmd, turnSpdCmd = sequentialSteer.send((dt,poseFused,currWaypoint))
                # forSpdCmd, turnSpdCmd = simultaneousSteer.send((dt,poseFused, currWaypoint))
                # forSpdCmd, turnSpdCmd, pursuitPt = pursuitSteer.send((dt, poseFused,prevWaypoint, currWaypoint))
                # forSpdCmd, turnSpdCmd, pursuitPt = customSteer.send((dt, poseFused,prevWaypoint, currWaypoint))

                if newLidar:
                    counterLidar += 1

                    # Section E - LiDAR processing and localization

                    rangesAdj, anglesAdj = ranging.adjust_and_subsample(lidar.distances, lidar.angles, 1680, 4)
                    rangesC, anglesC = None, None

                    #-------Replace the following lines with your code---------#

                    # Save reference LiDAR scan
                    # if (conditions for saving current scan):
                    #    refCollected = None
                    # ---------------------------------------------------------#

                    if refCollected and counterLidar%2==0:

                        # modify the following line to perform scan match on current LiDAR scan
                        matched = localization.scan_match(None, None, transRange=(0.0, 0.0), rotRange = 2*np.pi)

                        # Section F - Data display

                        # send data to scopes
                        sending = probe.send(name = 'Estimated Pose XY', 
                                             xyData= (elapsed_time(), [[currWaypoint[0], currWaypoint[1]],
                                                                       [poseFused[0], poseFused[1]],
                                                                       [localization.refX, localization.refY],
                                                                       [pursuitPt[0], pursuitPt[1]]]))
    #endregion

except KeyboardInterrupt:
    print('User interrupted.')
except HILError as h:
    print(h.get_error_message())
finally:
    localization.terminate()
    lidar.terminate()
    myQBot.terminate()
    keyboard.terminate()
    probe.terminate()