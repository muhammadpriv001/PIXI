import React, { useEffect, useState, useRef } from 'react';

interface DirectoryNode {
  name: string;
  path: string;
  type: 'drive' | 'directory' | 'file';
  size?: number;
  children?: DirectoryNode[];
  expanded: boolean;
}

interface DirectoryTreeProps {
  /** Called when a directory node is clicked/expanded */
  onNodeSelect: (node: DirectoryNode) => void;
}

/**
 * Real-time directory tree displaying drives and folder structure.
 * - Shows all available drives (C:, D:, etc.)
 * - Hierarchical directory listing up to 2 levels deep
 * - Click to expand/collapse directories
 * - Click on files to select them
 * - Hidden scrollbars
 */
export const DirectoryTree: React.FC<DirectoryTreeProps> = ({
  onNodeSelect,
}) => {
  const [drives, setDrives] = useState<string[]>([]);
  const [rootNodes, setRootNodes] = useState<DirectoryNode[]>([]);
  const [loading, setLoading] = useState(true);
  const treeRef = useRef<HTMLDivElement>(null);

  // Get available drives from Electron main process
  useEffect(() => {
    async function fetchDrives() {
      try {
        if ((window as any).pixiDesktop && (window as any).pixiDesktop.isElectron) {
          const result: any = await (window as any).pixiDesktop.getDriveRoots();
          if (Array.isArray(result)) {
            setDrives(result);
            // Create root nodes for each drive
            const nodes: DirectoryNode[] = result.map((drive: string) => ({
              name: drive.replace('\\', '') || 'Computer',
              path: drive,
              type: 'drive',
              expanded: true,
              children: [],
            }));
            setRootNodes(nodes);
          }
        }
        setLoading(false);
      } catch (err) {
        console.error('Failed to fetch drives:', err);
        setDrives(['C:\\']);
        setRootNodes([
          {
            name: 'C:\\',
            path: 'C:\\',
            type: 'drive',
            expanded: true,
            children: [],
          },
        ]);
        setLoading(false);
      }
    }

    fetchDrives();
  }, [onNodeSelect]);

  // Load directory contents for a node
  useEffect(() => {
    async function loadDirectory(node: DirectoryNode) {
      if (node.type !== 'drive' || node.children?.length > 0) return;

      try {
        setLoading(true);
        const result: any[] = await (window as any).pixiDesktop.listDirectory(
          node.path,
          2 // max depth
        );

        const children: DirectoryNode[] = result.map((item: any) => {
          if (item.type === 'directory') {
            return {
              name: item.name,
              path: item.path,
              type: 'directory',
              expanded: false,
              children: [],
            };
          } else {
            return {
              name: item.name,
              path: item.path,
              type: 'file',
              size: item.size || 0,
              expanded: false,
            };
          }
        });

        // Update the node with children
        setRootNodes((prev) =>
          prev.map((n) => (n.path === node.path ? { ...n, children } : n))
        );
      } catch (err) {
        console.error('Failed to load directory:', err);
      } finally {
        setLoading(false);
      }
    }

    // Load children for all drive roots initially
    rootNodes.forEach(loadDirectory);
  }, [rootNodes]);

  if (loading) {
    return (
      <div
        ref={treeRef}
        className="fixed top-0 left-0 z-50 w-64 h-full bg-black/80 border-r border-white/10 flex flex-col items-start pointer-events-auto"
      >
        <div className="w-full h-full flex items-center justify-center py-8">
          <div className="animate-spin rounded-full border-2 border-white/20 border-t-transparent w-8 h-8" />
        </div>
      </div>
    );
  }

  return (
    <div
      ref={treeRef}
      className="fixed top-0 left-0 z-50 w-64 h-full bg-black/80 border-r border-white/10 flex flex-col overflow-y-auto"
      style={{ scrollbarWidth: 'none', '-ms-overflow-style': 'none' }}
      onClick={(e) => {
        // Handle click outside to close if needed
        const clickedOnTree = e.target.closest('[data-node]');
        if (!clickedOnTree) return;
        const node = clickedOnTree.dataset.node
          ? JSON.parse(e.target.closest('[data-node]').dataset.node)
          : null;
        if (node) onNodeSelect(node);
      }}
    >
      {/* Drives Section */}
      {drives.length > 0 && (
        <div className="p-2 border-b border-white/10">
          <span className="text-xs text-white/60 font-medium mb-2 block">Drives</span>
          {drives.map((drive) => (
            <div
              key={drive}
              className="w-full px-2 py-1 rounded-md hover:bg-white/5 transition-colors"
              onClick={(e) => {
                e.stopPropagation();
                const driveNode: DirectoryNode = {
                  name: drive.replace('\\', '') || 'Computer',
                  path: drive,
                  type: 'drive',
                  expanded: true,
                  children: [],
                };
                onNodeSelect(driveNode);
              }}
            >
              <span className="text-xs text-white/40">{drive}</span>
            </div>
          ))}
        </div>
      )}

      {/* Root Directories */}
      {rootNodes.length > 0 && (
        <div className="flex-1 p-2 overflow-y-auto">
          <span className="text-xs text-white/60 font-medium mb-2 block">Computer</span>
          {rootNodes.map((node) => renderNode(node, onNodeSelect))}
        </div>
      )}
    </div>
  );
};

/**
 * Recursively render a directory node with expand/collapse functionality
 */
function renderNode(
  node: DirectoryNode,
  onSelect: (node: DirectoryNode) => void
): JSX.Element {
  const handleClick = (e: React.MouseEvent) => {
    e.stopPropagation();
    onSelect(node);
  };

  // If node has children, show toggle button
  const hasChildren = node.children?.length > 0 || node.type === 'drive';

  return (
    <div
      key={node.path}
      className="w-full px-2 py-1 rounded-md cursor-pointer hover:bg-white/5 transition-colors [&_>span]:text-sm [&_>span]:font-medium"
      onClick={handleClick}
      data-node={JSON.stringify(node)}
    >
      <div className="flex items-center justify-between w-full">
        <span
          className={`text-white/80 transition-all duration-150 ${
            node.type === 'drive'
              ? 'text-xs'
              : node.type === 'directory'
                ? 'text-sm'
                : 'text-xs'
          }`}
        >
          {node.type === 'drive' ? node.name : node.name.replace(/\\/g, '')}
        </span>
        {hasChildren && (
          <svg
            className="w-3 h-3 text-white/60"
            viewBox="0 0 24 24"
            fill="currentColor"
            aria-hidden="true"
          >
            <path d="M5.293 7.293a1 1 0 011.414 0L12 10.586l3.293-3.293a1 1 0 111.414 1.414l-4 4a1 1 0 01-1.414 0l-4-4a1 1 0 010-1.414z" />
          </svg>
        )}
      </div>
      {node.expanded && node.children?.length > 0 && (
        <div
          className="pl-4 pt-1 text-xs text-white/50 overflow-hidden max-h-0 transition-all duration-200"
        >
          {node.children?.map((child) => renderNode(child, onSelect))}
        </div>
      )}
    </div>
  );
};