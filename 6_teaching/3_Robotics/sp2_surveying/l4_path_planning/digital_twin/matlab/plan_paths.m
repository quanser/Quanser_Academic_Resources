%% plan_paths.m
% Load the warehouse graph JSON and run graph-search planners.

% Run this script first to generate paths and then run navigate_path.slx to
% load the path waypoints from the workspace and drive the QBot through the
% waypoints

% All planners share one best-first search loop and differ only in the 
% priority f(n) they use and in whether edges cost their length or count as
% one hop each
%
% For each planner the script prints the path and its metrics, draws the
% path over the full graph in its own subplot of one shared figure
% along with the expanded nodes and corresponding edges,
% colored by expansion order, saves that subplot
% as a PNG, and exports the path as a JSON file of [x, y] waypoints in
% meters in the map frame, one waypoint per line. The summary table printed
% to the console is also shown as text in the same figure, and the combined
% figure is saved as one PNG.
%
% The graph is held in three lookup tables 
% keyed by node or edge ID: nodes, edges, and adjacency 
% (see load_graph). 
% Waypoint arrays in this script are N x 2, one [x, y] row per waypoint.
%
% For Simulink, the script also leaves these variables in the base
% workspace for each planner, where <key> is the file-name key (bfs,
% dijkstra, astar, weighted_astar_w2, greedy):
%     wp_<key>          From Workspace structure holding the whole path as
%                       one constant maxWaypoints x 2 signal (see
%                       make_waypoint_signal for the format and padding)
%     pathResults       struct of each planner's node path, edge path,
%                       length, expansions, and unpadded N x 2 waypoints
% Run the script from the Command Window or the Editor so these variables
% land in the base workspace. The same variables are saved to a .mat file
% in outDir so a later MATLAB session can reload them without rerunning the
% planners.
%
% Requires MATLAB R2020a or later (local functions in scripts, jsondecode,
% exportgraphics).

%% Settings
graphFile = 'nodes_and_edges.json';  % graph exported as [nodes, edges]
startId   = 22;                              % start node ID
goalId    = 38;                             % goal node ID
outDir    = 'paths';                        % folder for the PNG, JSON, and MAT files

% Simulink output
maxWaypoints = 2000;      % fixed row count of every waypoint signal; must
                          % match the size the Simulink model expects

%% Load the graph
close all;
if ~isfolder(outDir)
    mkdir(outDir);
end
[nodes, edges, adjacency] = load_graph(graphFile);

%% Run each planner
% {figure title, file-name key, planner function}
% Each handle passes the graph tables to its planner, so every planner is
% called the same way: fn(startId, goalId).
planners = {
    'Breadth-first',     'bfs',               @(startId, goalId) bfs(nodes, adjacency, startId, goalId)
    'Dijkstra',          'dijkstra',          @(startId, goalId) dijkstra(nodes, adjacency, startId, goalId)
    'A*',                'astar',             @(startId, goalId) astar(nodes, adjacency, startId, goalId)
    'Weighted A* (w=2)', 'weighted_astar_w2', @(startId, goalId) weighted_astar(nodes, adjacency, startId, goalId, 2.0)
    'Greedy best-first', 'greedy',            @(startId, goalId) greedy(nodes, adjacency, startId, goalId)
};

startPos = nodes(startId);                 % waypoint signal for a planner that finds no path
pathResults = struct();
simVarNames = {};
% Summary table: one header row, then one row of values per planner. 
colHeaders = {'Planner', 'Hops', 'Length (m)', 'Expanded', 'Time (us)', 'Path'};
figHeaderFmt = '%-17s %4s  %10s  %8s  %10s';   % every column except Path
figRowFmt    = '%-17s %4d  %10.3f  %8d  %10.1f';
figNoPathFmt = '%-17s %4s  %10s  %8d  %10.1f';
headerFmt    = [figHeaderFmt '  %s'];          % console adds the Path column
rowFmt       = [figRowFmt '  %s'];
noPathFmt    = [figNoPathFmt '  %s'];
figWidth     = 17 + 1 + 4 + 2 + 10 + 2 + 8 + 2 + 10;
titleLines   = {sprintf('start %d -> goal %d', startId, goalId), ''};
tableLines   = [titleLines, {sprintf(headerFmt, colHeaders{:}), ...
                             repmat('-', 1, figWidth + 2 + 4)}];
figTableLines = [titleLines, {sprintf(figHeaderFmt, colHeaders{1:end-1}), ...
                              repmat('-', 1, figWidth)}];
fprintf('%s\n', tableLines{:});

% One figure holds every planner's result in a 2 x 4 grid of subplots: four
% planners across the top row and the fifth at the bottom left. The other
% three bottom-row tiles hold the summary table (added after the loop).
plotRows = 2;
plotCols = 4;
fig = figure('Name', sprintf('Planner comparison, %d to %d', startId, goalId), ...
             'NumberTitle', 'off', 'Color', 'w', 'WindowState', 'maximized');

for k = 1:size(planners, 1)
    [name, key, fn] = planners{k, :};
    ax = subplot(plotRows, plotCols, k, 'Parent', fig);

    % Untimed warm-up call so the first planner timed is not charged for
    % MATLAB's one-time function loading and JIT compilation.
    fn(startId, goalId);

    t0 = tic;
    [nodePath, edgePath, ~, st] = fn(startId, goalId);
    dt = toc(t0) * 1e6;                         % microseconds

    base = fullfile(outDir, sprintf('path_%s_%d_to_%d', key, startId, goalId));

    if isempty(nodePath)
        tableLines{end+1} = sprintf(noPathFmt, name, '-', '-', st.expanded, dt, 'no path found'); %#ok<SAGROW>
        figTableLines{end+1} = sprintf(figNoPathFmt, name, '-', '-', st.expanded, dt); %#ok<SAGROW>
        fprintf('%s\n', tableLines{end});
        plot_planner_result(ax, nodes, edges, name, startId, goalId, [], st, ...
            sprintf('no path found, %d nodes expanded', st.expanded));
        exportgraphics(ax, [base '.png'], 'Resolution', 150);

        % No path: hold the robot at the start
        pathResults.(key) = struct('name', name, 'nodePath', [], 'edgePath', [], ...
            'length', inf, 'expanded', st.expanded, 'waypoints', zeros(0, 2));
        simVarNames = [simVarNames, store_waypoint_signal(key, startPos, maxWaypoints)]; %#ok<AGROW>
        continue;
    end

    pathLen = path_length(edges, edgePath);
    wp = path_to_waypoints(nodes, edges, nodePath, edgePath);
    export_waypoints([base '.json'], wp);

    tableLines{end+1} = sprintf(rowFmt, name, numel(edgePath), pathLen, st.expanded, dt, ...
        ['[' ids_to_str(nodePath) ']']); %#ok<SAGROW>
    figTableLines{end+1} = sprintf(figRowFmt, name, numel(edgePath), pathLen, st.expanded, dt); %#ok<SAGROW>
    fprintf('%s\n', tableLines{end});

    plot_planner_result(ax, nodes, edges, name, startId, goalId, wp, st, ...
        sprintf('%d hops, %.2f m, %d nodes expanded', ...
                numel(edgePath), pathLen, st.expanded));
    exportgraphics(ax, [base '.png'], 'Resolution', 150);

    % Workspace variables for Simulink
    pathResults.(key) = struct('name', name, 'nodePath', nodePath, 'edgePath', edgePath, ...
        'length', pathLen, 'expanded', st.expanded, 'waypoints', wp);
    simVarNames = [simVarNames, store_waypoint_signal(key, wp, maxWaypoints)]; %#ok<AGROW>
end

% One vertical colorbar for every subplot, placed in the gap to the right of
% the last plot
axPos = ax.Position;
cb = colorbar(ax);
ax.Position = axPos;
cb.Position = [axPos(1) + axPos(3) + 0.02, axPos(2), 0.012, axPos(4)];
cb.Label.String = 'Expansion order';

% One legend for every subplot, built from the last plot's entries and 
% placed to the right of the colorbar, clear of its label
lg = legend(ax, 'FontSize', 10, 'Interpreter', 'none');
lg.Units = 'normalized';
lgSize = lg.Position(3:4);
lg.Position = [cb.Position(1) + cb.Position(3) + 0.05, ...
               axPos(2) + (axPos(4) - lgSize(2)) / 2, lgSize];

% Summary table as plain monospaced text in the remaining bottom-row tiles.
% A temporary axes spanning tiles 6 to 8 gives the area's position; the
% left edge is then moved right to clear the legend.
tmpAx = subplot(plotRows, plotCols, plotCols + 2:2 * plotCols, 'Parent', fig);
tablePos = tmpAx.Position;
delete(tmpAx);
tableLeft = lg.Position(1) + lg.Position(3) + 0.03;
tablePos = [tableLeft, tablePos(2), tablePos(1) + tablePos(3) - tableLeft, tablePos(4)];
annotation(fig, 'textbox', tablePos, 'String', figTableLines, ...
           'FontName', 'FixedWidth', 'FontSize', 11, 'Interpreter', 'none', ...
           'EdgeColor', 'none', 'FitBoxToText', 'off', ...
           'HorizontalAlignment', 'left', 'VerticalAlignment', 'middle');

exportgraphics(fig, fullfile(outDir, sprintf('all_planners_%d_to_%d.png', startId, goalId)), ...
               'Resolution', 150);

%% Save the workspace variables for Simulink
matFile = fullfile(outDir, sprintf('waypoints_%d_to_%d.mat', startId, goalId));
save(matFile, simVarNames{:}, 'pathResults');
fprintf('\nSimulink: %s saved to %s\n', strjoin(simVarNames, ', '), matFile);


%% ========================================================================
%  Local functions
%  ========================================================================

% -------------------------------------------------------------------------
% Loading
% -------------------------------------------------------------------------
function [nodes, edges, adjacency] = load_graph(path)
%LOAD_GRAPH Read the [nodes, edges] graph JSON and build lookup tables
%   keyed by ID.
%   [nodes, edges, adjacency] = LOAD_GRAPH(path) returns three
%   containers.Map tables, keyed by the node and edge IDs in the file:
%     nodes      node ID -> 1 x 2 position [x, y] (m)
%     edges      edge ID -> struct with fields
%                  a, b       end-node IDs
%                  len        edge length (m)
%                  waypoints  M x 2 intermediate points ordered from a to b
%     adjacency  node ID -> K x 3 array whose rows are
%                [neighbor ID, edge ID, edge length]

    raw = jsondecode(fileread(path));
    if ~iscell(raw) || numel(raw) ~= 2
        error('load_graph:format', ...
              'Expected a JSON array [nodes, edges] in %s.', path);
    end
    nodesRaw = as_cell(raw{1});
    edgesRaw = as_cell(raw{2});

    nodes = containers.Map('KeyType', 'double', 'ValueType', 'any');
    adjacency = containers.Map('KeyType', 'double', 'ValueType', 'any');
    for i = 1:numel(nodesRaw)
        n = nodesRaw{i};
        nodes(n.id) = reshape(double(n.pose), 1, 2);
        adjacency(n.id) = zeros(0, 3);          % filled in from the edges below
    end

    edges = containers.Map('KeyType', 'double', 'ValueType', 'any');
    for k = 1:numel(edgesRaw)
        e = edgesRaw{k};
        a = e.nodeA;
        b = e.nodeB;
        w = double(e.len);
        edges(e.id) = struct('a', a, 'b', b, 'len', w, ...
                             'waypoints', decode_waypoints(e.waypoints));
        adjacency(a) = [adjacency(a); b, e.id, w];   % undirected: add both ways
        adjacency(b) = [adjacency(b); a, e.id, w];
    end
end

function c = as_cell(x)
%AS_CELL jsondecode returns a struct array when every object in a JSON
%   array has the same fields and a cell array otherwise. Return a cell
%   array either way.
    if iscell(x)
        c = x(:);
    else
        c = num2cell(x(:));
    end
end

function wp = decode_waypoints(raw)
%DECODE_WAYPOINTS Convert an edge's waypoints, stored in the JSON as
%   [[x1, ..., xM], [y1, ..., yM]], into an M x 2 array.
    if iscell(raw)                              % e.g. [[], []]
        rows = cellfun(@(r) reshape(double(r), 1, []), raw, 'UniformOutput', false);
        raw = vertcat(rows{:});
    end
    if isempty(raw)
        wp = zeros(0, 2);
        return;
    end
    if size(raw, 1) ~= 2
        error('load_graph:waypoints', ...
              'Edge waypoints must be [[x...], [y...]] (2 rows).');
    end
    wp = double(raw).';
end

% -------------------------------------------------------------------------
% Heuristics (n and goal are node IDs)
% -------------------------------------------------------------------------
function h = euclidean(nodes, n, goal)
%EUCLIDEAN % Implement this function to calculate the Euclidean distance
% in m from node n to the goal node.
    h = 0;
end

function h = zero(~, ~, ~)
%ZERO Zero heuristic: h(n) for every node.
    h = 0;
end

% -------------------------------------------------------------------------
% Generic best-first search
% -------------------------------------------------------------------------
function [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId, ...
                                                  gWeight, hWeight, heuristic, unitCost)
%BEST_FIRST_SEARCH Search from startId to goalId with the priority
%   f(n) = gWeight*g(n) + hWeight*h(n).
%
%   Inputs
%     nodes      node table from load_graph, used by the heuristic
%     adjacency  adjacency table from load_graph
%     startId    start node ID
%     goalId     goal node ID
%     gWeight    weight on the cost-to-come g(n)             (default 1)
%     hWeight    weight on the heuristic h(n)                (default 1)
%     heuristic  function handle h = heuristic(nodes, n, goal) on
%                node IDs                                    (default @euclidean)
%     unitCost   if true, every edge costs 1 so g(n) counts hops;
%                otherwise edges cost their length (m)       (default false)
%
%   Outputs
%     nodePath   node IDs from start to goal, or [] if unreachable
%     edgePath   edge IDs traversed, one fewer than nodePath
%     cost       path cost in meters, or in hops when unitCost is true;
%                Inf if unreachable
%     stats      struct with fields
%                  expanded         number of nodes expanded
%                  expansion_order  node IDs in expansion order
%                  expansion_edges  for each entry of expansion_order, the
%                                   edge ID the node was reached by when it
%                                   was expanded (NaN for the start node)
%
%   The open list is an array with one [f, node ID] row per entry, searched
%   with min(). Rows are only ever appended or removed, so min() returning
%   the first minimum breaks ties in f by insertion order.

    if nargin < 5 || isempty(gWeight),   gWeight = 1;            end
    if nargin < 6 || isempty(hWeight),   hWeight = 1;            end
    if nargin < 7 || isempty(heuristic), heuristic = @euclidean; end
    if nargin < 8 || isempty(unitCost),  unitCost = false;       end

    g = containers.Map('KeyType', 'double', 'ValueType', 'double');
    g(startId) = 0;
    cameFrom = containers.Map('KeyType', 'double', 'ValueType', 'any');
    cameFrom(startId) = [];                     % node ID -> [parent ID, edge ID]; [] marks the start
    closed = containers.Map('KeyType', 'double', 'ValueType', 'logical');  % used as a set
    openList = [hWeight * heuristic(nodes, startId, goalId), startId];
    expanded = zeros(1, 0);
    expandedEdges = zeros(1, 0);

    while ~isempty(openList)
        % ===================== Step 4 ======================
        % remove the node with the lowest priority value from the open list
        % and assign its node ID to u
        
        % skip u if it is already in closed
        % otherwise add it to closed and to expanded

        parent = cameFrom(u);        % final parent, fixed once u is closed
        % The following lines update expandedEdges, which stores, for each 
        % expanded node, the ID of the edge it was reached by.
        if isempty(parent) 
            expandedEdges(end+1) = NaN; 
        else
            expandedEdges(end+1) = parent(2); 
        end
    
        % ===================== Step 5 ======================
        % if (current node is the goal position)
            % ----------------- 5a -------------------
            % nodePath = 
            % edgePath = 
            % ----------------- 5b -------------------
            % build path from goal to start
            
            % ----------------- 5c -------------------
            % reverse both lists to go from start to goal

            % ----------------- 5d -------------------
            % cost = g(goalId);
            % stats = struct('expanded', numel(expanded), 'expansion_order', expanded, ...
                          % 'expansion_edges', expandedEdges);
            % return;
        % end

        % ===================== Step 6 ======================
        % neighbours = adjacency(u);
        % for r = 1:size(neighbours, 1)
        %     v = neighbours(r, 1);
        %     eid = neighbours(r, 2);
        %     length = neighbours(r, 3);
            % ----------------- 6a -------------------
            % check if v is in the closed set 

            % ----------------- 6b -------------------
            % if unitCost
               % gNew = g(u) + 1;                % BFS counts hops
            % else
               % gNew = g(u) + length;                % others count meters
            % end

            % ----------------- 6c -------------------
            % if (cost to get to v through u is lower than current
            %       cost to get to v found so far or
            %          v has not been reached yet)
                % --------- i -----------
                % update lowest cost to v

                % --------- ii -----------
                % set u as the parent node for the lowest cost to v

                % --------- iii -----------
                % compute the f for v

                % --------- iv -----------
                % add an entry for v to the open list 
            % end
            % ================================================
       % end
    end

    nodePath = [];
    edgePath = [];
    cost = inf;
    stats = struct('expanded', numel(expanded), 'expansion_order', expanded, ...
                   'expansion_edges', expandedEdges);
end

% -------------------------------------------------------------------------
% Planner wrappers
% -------------------------------------------------------------------------
% Complete the function wrappers below by passing in the appropriate
% arguments to best_first_search
function [nodePath, edgePath, cost, stats] = bfs(nodes, adjacency, startId, goalId)
%BFS Breadth-first search
    [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId);
end

function [nodePath, edgePath, cost, stats] = dijkstra(nodes, adjacency, startId, goalId)
%DIJKSTRA Dijkstra's algorithm
    [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId);
end

function [nodePath, edgePath, cost, stats] = astar(nodes, adjacency, startId, goalId)
%ASTAR A* search 
    [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId);
end

function [nodePath, edgePath, cost, stats] = weighted_astar(nodes, adjacency, startId, goalId, w)
%WEIGHTED_ASTAR Weighted A* search 
    [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId);
end

function [nodePath, edgePath, cost, stats] = greedy(nodes, adjacency, startId, goalId)
%GREEDY Greedy best-first search
    [nodePath, edgePath, cost, stats] = best_first_search(nodes, adjacency, startId, goalId);
end

% -------------------------------------------------------------------------
% Measuring and following a path
% -------------------------------------------------------------------------
function total = path_length(edges, edgePath)
%PATH_LENGTH Driven length of a path in meters, whatever cost the planner
%   optimized. Check isempty(nodePath) for an unreachable goal before
%   calling; an empty edgePath here returns 0 (start equals goal).
    total = 0;
    for i = 1:numel(edgePath)
        total = total + edges(edgePath(i)).len;
    end
end

function waypoints = path_to_waypoints(nodes, edges, nodePath, edgePath)
%PATH_TO_WAYPOINTS Stitch node positions and edge waypoints into one N x 2
%   array from start to goal, reversing edges traversed from node b to
%   node a.
    pts = {nodes(nodePath(1))};
    for i = 1:numel(edgePath)
        u = nodePath(i);
        e = edges(edgePath(i));
        if e.a == u
            wp = e.waypoints;
            v = e.b;
        else
            wp = flipud(e.waypoints);
            v = e.a;
        end
        pts(end+1:end+2) = {wp, nodes(v)};
    end
    waypoints = vertcat(pts{:});
end

% -------------------------------------------------------------------------
% Exporting waypoint files
% -------------------------------------------------------------------------
function export_waypoints(filepath, waypoints)
%EXPORT_WAYPOINTS Write an N x 2 waypoint array to JSON as a list of
%   [x, y] pairs, in meters in the map frame, one waypoint per line:
%       [
%         [0.6, -0.3],
%         [0.61, -0.3],
%         ...
%       ]
%   jsondecode(fileread(filepath)) returns the N x 2 array.
    lines = cell(1, size(waypoints, 1));
    for i = 1:size(waypoints, 1)
        lines{i} = sprintf('  [%s, %s]', fmt_num(waypoints(i, 1)), fmt_num(waypoints(i, 2)));
    end
    fid = fopen(filepath, 'w');
    if fid < 0
        error('export_waypoints:open', 'Could not open %s for writing.', filepath);
    end
    closer = onCleanup(@() fclose(fid));
    fprintf(fid, '[\n%s\n]\n', strjoin(lines, sprintf(',\n')));
end

function s = fmt_num(x)
%FMT_NUM Round to 4 decimals and drop trailing zeros, keeping at least one
%   digit after the point
    s = regexprep(sprintf('%.4f', x), '0+$', '');
    if s(end) == '.'
        s = [s '0'];
    end
end

% -------------------------------------------------------------------------
% Simulink waypoint signals
% -------------------------------------------------------------------------
function sig = make_waypoint_signal(waypoints, maxRows)
%MAKE_WAYPOINT_SIGNAL Package an N x 2 waypoint array as a From Workspace
%   "structure with time" that outputs the whole path as one constant
%   maxRows x 2 signal for the entire simulation.
%
%   The path is padded to maxRows rows by repeating its last row (the goal),
%   so the signal size is the same for every path and planner and the
%   Simulink model does not need to be recompiled when the path length
%   changes. A waypoint selector that runs past the last valid row keeps
%   targeting the goal.
%
%   The same matrix is stored at t = 0 and t = 1 so that signals.values is
%   explicitly maxRows x 2 x 2 (MATLAB drops a trailing singleton
%   dimension). With interpolation off and the final value held, the block
%   outputs this matrix at every time step.
    n = size(waypoints, 1);
    if n > maxRows
        error('make_waypoint_signal:tooLong', ...
              ['Path has %d waypoints but maxWaypoints is %d. Increase ', ...
               'maxWaypoints and the matching size in the Simulink model.'], n, maxRows);
    end
    padded = [waypoints; repmat(waypoints(end, :), maxRows - n, 1)];
    sig.time = [0; 1];
    sig.signals.values = cat(3, padded, padded);
    sig.signals.dimensions = [maxRows, 2];
end

function names = store_waypoint_signal(key, waypoints, maxRows)
%STORE_WAYPOINT_SIGNAL Create wp_<key> in the calling script's workspace
%   and return its name in a cell array. When the script is run from the
%   Command Window or the Editor, that is the base workspace, which is
%   where Simulink looks for From Workspace data.
    names = {['wp_' key]};
    assignin('caller', names{1}, make_waypoint_signal(waypoints, maxRows));
end

% -------------------------------------------------------------------------
% Plotting and reporting
% -------------------------------------------------------------------------
function plot_planner_result(ax, nodes, edges, titleStr, startId, goalId, waypoints, stats, subtitleStr)
%PLOT_PLANNER_RESULT Draw the full graph with one planner's search and path
%   on top into the axes ax (for example, one subplot). Pass [] for
%   waypoints when no path was found.
%
%   The nodes the planner expanded, and the edge each one was reached by,
%   are colored by expansion order on a fixed color scale, so every
%   subplot shares one scale and one colorbar can serve them all.
    
    coolwarm = [0.2298 0.2987 0.7537
                0.5530 0.6889 0.9954
                0.8654 0.8654 0.8654
                0.9580 0.6028 0.4818
                0.7057 0.0156 0.1502];
    cmap = colormap(interp1(linspace(0,1,5), coolwarm, linspace(0,1,256)));

    colorRange = [0, double(nodes.Count) - 1];                       % expansion order mapped to the ends of cmap
    hold(ax, 'on');
    colormap(ax, cmap);
    set(ax, 'CLim', colorRange);
    grid(ax, 'off');
    box(ax, 'on');

    % Full graph: every edge drawn along its waypoints, then the nodes
    edgeIds = cell2mat(keys(edges));
    for k = 1:numel(edgeIds)
        e = edges(edgeIds(k));
        xy = [nodes(e.a); e.waypoints; nodes(e.b)];
        h = plot(ax, xy(:, 1), xy(:, 2), '-', 'Color', [0.65 0.65 0.65], ...
                 'LineWidth', 1, 'DisplayName', 'edges');
        if k > 1
            set(h, 'HandleVisibility', 'off');  % one legend entry for all edges
        end
    end
    nodeIds = cell2mat(keys(nodes));
    nodePos = values(nodes);
    pos = vertcat(nodePos{:});                  % V x 2, row i belongs to nodeIds(i)
    plot(ax, pos(:, 1), pos(:, 2), 'o', 'MarkerSize', 5, ...
         'MarkerFaceColor', [0.25 0.25 0.25], 'MarkerEdgeColor', 'none', ...
         'DisplayName', 'nodes');

    % Search: the edge each expanded node was reached by, drawn slightly
    % wider than the map, then the expanded nodes, both colored by
    % expansion order (1 = popped first)
    order = 1:numel(stats.expansion_order);
    orderColors = interp1(linspace(colorRange(1), colorRange(2), size(cmap, 1)), ...
                          cmap, min(max(order, colorRange(1)), colorRange(2)));
    for i = order
        eid = stats.expansion_edges(i);
        if isnan(eid)                           % start node: no incoming edge
            continue;
        end
        e = edges(eid);
        xy = [nodes(e.a); e.waypoints; nodes(e.b)];
        plot(ax, xy(:, 1), xy(:, 2), '-', 'Color', orderColors(i, :), ...
             'LineWidth', 4, 'HandleVisibility', 'off');
    end
    expPos = cell2mat(arrayfun(@(id) nodes(id), stats.expansion_order(:), ...
                               'UniformOutput', false));
    if ~isempty(expPos)
        scatter(ax, expPos(:, 1), expPos(:, 2), 150, order(:), 'filled', ...
                'MarkerEdgeColor', [0.5 0.5 0.5], 'DisplayName', 'expanded');
    end

    % Planned path, start, and goal
    if ~isempty(waypoints)
        plot(ax, waypoints(:, 1), waypoints(:, 2), '-', 'Color', [0.05 0.95 0.1], ...
             'LineWidth', 2.5, 'DisplayName', ['path']);
    end
    sxy = nodes(startId);
    gxy = nodes(goalId);
    % Mark the start and goal nodes; both are scatter objects so they
    % appear in the shared legend
    scatter(ax, sxy(1), sxy(2), 100, 'd', 'MarkerFaceColor', 'g', ...
            'MarkerEdgeColor', 'w', 'DisplayName', 'start');
    scatter(ax, gxy(1), gxy(2), 150, 'x', 'MarkerEdgeColor', 'g', ...
            'LineWidth', 2.5, 'DisplayName', 'goal');

    % Node ID labels, drawn last so they sit on top of the expanded-node
    % markers, search edges, and path (later objects are drawn over earlier
    % ones)
    labels = arrayfun(@(id) sprintf(' %d', id), nodeIds, 'UniformOutput', false);
    text(ax, pos(:, 1), pos(:, 2), labels, 'FontSize', 8, ...
         'VerticalAlignment', 'bottom', 'Color', [0.25 0.25 0.25]);

    % Set axis scaling and limits
    axis(ax, 'equal');
    xlim(ax, [-1.7, 1.7]); 
    ylim(ax, [-1.7, 1.7]);
    xticks(ax, [-1, 0, 1]);
    yticks(ax, [-1, 0, 1]);
    xlabel(ax, 'x (m)');
    ylabel(ax, 'y (m)');
    if isempty(subtitleStr)
        title(ax, titleStr, 'Interpreter', 'none');
    else
        title(ax, {titleStr, subtitleStr}, 'Interpreter', 'none');
    end
    hold(ax, 'off');
end

function s = ids_to_str(ids)
%IDS_TO_STR Format node IDs as a comma-separated list, e.g. "4, 7, 13".
    s = strjoin(arrayfun(@(x) sprintf('%d', x), ids, 'UniformOutput', false), ', ');
end