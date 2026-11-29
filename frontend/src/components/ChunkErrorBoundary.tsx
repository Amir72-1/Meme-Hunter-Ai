import { Component, type ErrorInfo, type ReactNode } from "react";

type Props = { children: ReactNode };
type State = { message: string | null };

function isChunkFailure(error: unknown): boolean {
  const text = error instanceof Error ? error.message : String(error ?? "");
  return /Failed to fetch dynamically imported module|Loading chunk|Importing a module script failed|error loading dynamically imported module/i.test(
    text,
  );
}

export class ChunkErrorBoundary extends Component<Props, State> {
  state: State = { message: null };

  static getDerivedStateFromError(error: unknown): State {
    if (isChunkFailure(error)) {
      return { message: "A UI chunk failed to load. Refresh the page. No market values were invented." };
    }
    return { message: "This view failed to render. Stored backend data was not modified." };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("workspace render failure", error, info.componentStack);
  }

  render() {
    if (this.state.message) {
      return (
        <div className="rounded-xl border border-amber-500/40 bg-amber-950/40 p-4 text-sm text-amber-100">
          <p className="font-medium">Workspace unavailable</p>
          <p className="mt-1 text-zinc-300">{this.state.message}</p>
        </div>
      );
    }
    return this.props.children;
  }
}
