#-----------------------------------------------------------------------------#
#--------- --------Skills Progression 3 - Path Navigation---------------------#
#-----------------------------------------------------------------------------#
#------------------------------Lab 3 - Observer-------------------------------#
#-----------------------------------------------------------------------------#

from pal.utilities.probe import Observer

observer = Observer()

observer.add_xy_scope(numSignals=4, 
                    name = 'Estimated XY Pose',
                    signalNames=['Current Waypoint', 
                                 'Fused Pos Estimate', 
                                 'Ref LiDAR Scan',
                                 'pursuit pt'])


observer.launch()