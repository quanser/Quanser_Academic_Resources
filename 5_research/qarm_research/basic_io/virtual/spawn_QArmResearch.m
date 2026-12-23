% close all;
% clear all;
% clc;
addpath('D:\GitHub\QLabsPublic\matlab\qvl')
addpath('D:\GitHub\Quanser_Interactive_Labs_Resources_Private\matlab\qvl')

qlabs = QuanserInteractiveLabs();
disp("Connecting to QLabs");

connection_established = qlabs.open('localhost');

if connection_established == false
    disp("Failed to open connection.")
    return
end


disp('Connected')

qlabs.destroy_all_spawned_actors();

hQArmResearch = QLabsQArmResearch(qlabs);
hQArmResearch.spawn([0,0,0], [0,0,0]);



qlabs.close();
disp('All done!');