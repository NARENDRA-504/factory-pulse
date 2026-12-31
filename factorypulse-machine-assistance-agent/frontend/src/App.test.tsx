import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import App from "./App";

afterEach(() => {
  cleanup();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
  vi.restoreAllMocks();
});

describe("Machine assistance console", () => {
  it("explains the safety boundary and does not invent an event before one is submitted", () => {
    render(<App />);
    expect(screen.getByText("Human review required")).toBeInTheDocument();
    expect(screen.getByText("No event analyzed")).toBeInTheDocument();
    expect(screen.getByText(/not real FactoryPulse detections/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit event & analyze/i })).toBeDisabled();
  });

  it("prefills only the machine ID when opened from FactoryPulse", () => {
    window.history.replaceState({}, "", "/?source=factorypulse&machine_id=MCH-004");
    render(<App />);

    expect(screen.getByLabelText("Machine ID")).toHaveValue("MCH-004");
    expect(screen.getByLabelText("Incident ID")).toHaveValue("");
    expect(screen.getByLabelText("Actual value")).toHaveValue(null);
    expect(screen.getByRole("note")).toHaveTextContent(/does not transfer incident details or sensor readings/i);
  });

  it("does not insert sample event values when FactoryPulse has no selected machine", () => {
    window.history.replaceState({}, "", "/?source=factorypulse");
    render(<App />);

    expect(screen.getByLabelText("Machine ID")).toHaveValue("");
    expect(screen.getByLabelText("Incident ID")).toHaveValue("");
    expect(screen.getByLabelText("Abnormality")).toHaveValue("");
    expect(screen.getByLabelText("Actual value")).toHaveValue(null);
  });
});
