import { render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { ChunkErrorBoundary } from "./ChunkErrorBoundary";

function Boom(): ReactElement {
  throw new Error("Failed to fetch dynamically imported module");
}

describe("ChunkErrorBoundary", () => {
  it("shows a chunk-load warning without inventing values", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <ChunkErrorBoundary>
        <Boom />
      </ChunkErrorBoundary>,
    );
    expect(screen.getByText("Workspace unavailable")).toBeInTheDocument();
    expect(screen.getByText(/UI chunk failed to load/i)).toBeInTheDocument();
    expect(screen.getByText(/No market values were invented/i)).toBeInTheDocument();
    spy.mockRestore();
  });
});
