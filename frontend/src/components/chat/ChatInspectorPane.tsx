import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { ArtifactsPanel } from "@/components/chat/ArtifactsPanel";
import { MAX_INSPECTOR_WIDTH, MIN_INSPECTOR_WIDTH } from "@/stores/uiStore";

export function ChatInspectorPane({
  chatRootRef,
  isWide,
  inspectorOpen,
  inspectorDrawerOpen,
  inspectorWidth,
  setInspectorWidth,
  resetInspectorWidth,
  toggleInspector,
  setInspectorDrawerOpen,
  dockRoot,
  dockRefreshKey,
}: {
  chatRootRef: RefObject<HTMLDivElement | null>;
  isWide: boolean;
  inspectorOpen: boolean;
  inspectorDrawerOpen: boolean;
  inspectorWidth: number;
  setInspectorWidth: (width: number) => void;
  resetInspectorWidth: () => void;
  toggleInspector: () => void;
  setInspectorDrawerOpen: (open: boolean) => void;
  dockRoot: string | null;
  dockRefreshKey: number;
}) {
  const [resizingInspector, setResizingInspector] = useState(false);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => () => dragCleanupRef.current?.(), []);

  const startInspectorResize = useCallback(
    (mode: "inline" | "drawer") => (e: React.PointerEvent<HTMLDivElement>) => {
      e.preventDefault();
      e.stopPropagation();
      dragCleanupRef.current?.();

      const startX = e.clientX;
      const startW = inspectorWidth;
      setResizingInspector(true);
      const prevUserSelect = document.body.style.userSelect;
      document.body.style.userSelect = "none";

      const onMove = (ev: PointerEvent) => {
        const delta = startX - ev.clientX;
        const measuredW = chatRootRef.current?.clientWidth ?? 0;
        const containerW = measuredW > 0 ? measuredW : window.innerWidth;
        const maxW =
          mode === "inline"
            ? Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, containerW - 360),
              )
            : Math.min(
                MAX_INSPECTOR_WIDTH,
                Math.max(MIN_INSPECTOR_WIDTH, Math.floor(window.innerWidth * 0.9)),
              );
        const next = Math.min(maxW, Math.max(MIN_INSPECTOR_WIDTH, Math.round(startW + delta)));
        setInspectorWidth(next);
      };

      const cleanup = () => {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", cleanup);
        window.removeEventListener("pointercancel", cleanup);
        document.body.style.userSelect = prevUserSelect;
        setResizingInspector(false);
        dragCleanupRef.current = null;
      };

      dragCleanupRef.current = cleanup;
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", cleanup);
      window.addEventListener("pointercancel", cleanup);
    },
    [chatRootRef, inspectorWidth, setInspectorWidth],
  );

  const handleInspectorKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth + 24);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        setInspectorWidth(inspectorWidth - 24);
      } else if (e.key === "Home") {
        e.preventDefault();
        resetInspectorWidth();
      }
    },
    [inspectorWidth, setInspectorWidth, resetInspectorWidth],
  );

  if (isWide && inspectorOpen) {
    return (
      <>
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="调整产出文件面板宽度"
          aria-valuemin={MIN_INSPECTOR_WIDTH}
          aria-valuemax={MAX_INSPECTOR_WIDTH}
          aria-valuenow={inspectorWidth}
          tabIndex={0}
          title="拖动调整宽度（双击恢复默认）"
          data-testid="inspector-resize-handle"
          onPointerDown={startInspectorResize("inline")}
          onDoubleClick={resetInspectorWidth}
          onKeyDown={handleInspectorKeyDown}
          className={`group relative w-1 shrink-0 cursor-col-resize select-none border-l border-edge transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none ${
            resizingInspector ? "bg-accent/55" : "bg-transparent"
          }`}
        >
          <span aria-hidden className="absolute inset-y-0 -left-1 -right-1" />
        </div>
        <div
          data-testid="inspector-inline-pane"
          style={{
            width: `${inspectorWidth}px`,
            maxWidth: `min(${MAX_INSPECTOR_WIDTH}px, calc(100% - 360px))`,
          }}
          className="flex h-full shrink-0 flex-col bg-canvas"
        >
          <ArtifactsPanel
            rootRelPath={dockRoot}
            refreshKey={dockRefreshKey}
            onCollapse={toggleInspector}
          />
        </div>
      </>
    );
  }

  if (!isWide && inspectorDrawerOpen) {
    return (
      <div
        data-testid="inspector-drawer"
        className="fixed inset-0 z-30 bg-black/20"
        onMouseDown={() => setInspectorDrawerOpen(false)}
      >
        <aside
          aria-label="检查器"
          style={{ width: `${inspectorWidth}px`, maxWidth: "90vw" }}
          className="absolute bottom-0 right-0 top-0 border-l border-edge bg-canvas shadow-xl"
          onMouseDown={(e) => e.stopPropagation()}
        >
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="调整产出文件面板宽度"
            aria-valuemin={MIN_INSPECTOR_WIDTH}
            aria-valuemax={MAX_INSPECTOR_WIDTH}
            aria-valuenow={inspectorWidth}
            tabIndex={0}
            title="拖动调整宽度（双击恢复默认）"
            data-testid="inspector-drawer-resize-handle"
            onPointerDown={startInspectorResize("drawer")}
            onDoubleClick={resetInspectorWidth}
            onKeyDown={handleInspectorKeyDown}
            className={`absolute bottom-0 left-0 top-0 z-10 w-1.5 -translate-x-1/2 cursor-col-resize select-none transition-colors hover:bg-accent/40 focus:bg-accent/50 focus:outline-none ${
              resizingInspector ? "bg-accent/55" : "bg-transparent"
            }`}
          />
          <div className="flex h-full w-full flex-col">
            <ArtifactsPanel
              rootRelPath={dockRoot}
              refreshKey={dockRefreshKey}
              onCollapse={() => setInspectorDrawerOpen(false)}
            />
          </div>
        </aside>
      </div>
    );
  }

  return null;
}
