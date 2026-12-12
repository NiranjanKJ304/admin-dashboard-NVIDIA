import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CampusApiClient } from "../api/client";
import { sha256BytesFallback, sha256Challenge } from "../auth/oidc";
import { AdminDashboard } from "../components/AdminDashboard";
import { ModeBanner } from "../components/ModeBanner";
import { StudentDashboard } from "../components/StudentDashboard";
import type { StudentDashboardData, SystemInfo } from "../types";

const simSystemInfo: SystemInfo = {
  gpu_mode: "SIMULATED",
  mode_label: "Simulation",
  is_simulation: true,
  isolation_notice: "Simulation mode: CPU-only student containers.",
  oidc_authority: "http://localhost:8080/auth/realms/campus-gpu-lab",
  oidc_realm: "campus-gpu-lab",
  oidc_client_id: "campus-web",
};

describe("Campus GPU Lab UI", () => {
  it("renders Simulation mode banner clearly", () => {
    render(<ModeBanner systemInfo={simSystemInfo} />);
    expect(screen.getByText("Simulation")).toBeInTheDocument();
    expect(screen.getByText(/CPU-only student containers/i)).toBeInTheDocument();
  });

  it("renders Admin dashboard tabs and profile capacity details", async () => {
    const api = new CampusApiClient(async () => "tok");
    vi.spyOn(api, "listStudents").mockResolvedValue([]);
    vi.spyOn(api, "listInventory").mockResolvedValue([]);
    vi.spyOn(api, "listProfiles").mockResolvedValue([]);
    vi.spyOn(api, "listAssignments").mockResolvedValue([]);
    vi.spyOn(api, "listSessions").mockResolvedValue([]);
    vi.spyOn(api, "listAuditLogs").mockResolvedValue([]);

    render(<AdminDashboard api={api} systemInfo={simSystemInfo} />);

    await waitFor(() => {
      expect(screen.getByText(/Create Student Account/i)).toBeInTheDocument();
    });
    expect(screen.getByRole("button", { name: /Students/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /GPU Inventory/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Assignments/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Sessions/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Audit Log/i })).toBeInTheDocument();
  });

  it("renders Student dashboard busy state and persistence message", async () => {
    const api = new CampusApiClient(async () => "tok");
    const busyDash: StudentDashboardData = {
      gpu_mode: "SPARK",
      mode_label: "DGX Spark",
      is_simulation: false,
      student: {
        id: "u1",
        keycloak_sub: "sub-1",
        username: "bob",
        email: "bob@campus.edu",
        full_name: "Bob Student",
        role: "student",
        is_enabled: true,
      },
      assignment: {
        id: "a1",
        student_id: "u1",
        student_username: "bob",
        student_full_name: "Bob Student",
        mode: "SPARK",
        profile_name: "Full Spark GPU",
        nominal_vram_gb: null,
        compute_capacity: "Full GPU (100%)",
        is_simulated: false,
        status: "active",
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        assigned_by_username: "admin1",
        revoked_by_username: null,
        revoked_at: null,
        notes: null,
        created_at: new Date().toISOString(),
      },
      session: null,
      availability_status: "busy",
      can_launch: false,
      can_stop: false,
      status_message: "GPU busy: all 'Full Spark GPU' resources are currently in use by other students.",
    };

    vi.spyOn(api, "getStudentDashboard").mockResolvedValue(busyDash);

    render(<StudentDashboard api={api} />);

    await waitFor(() => {
      expect(screen.getAllByText(/Full Spark GPU/).length).toBeGreaterThan(0);
    });
    expect(screen.getByText(/GPU busy:/i)).toBeInTheDocument();
    expect(screen.getByText("N/A (Unified)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Launch JupyterLab/i })).toBeDisabled();
    expect(screen.getByText(/private persistent volume/i)).toBeInTheDocument();
  });

  it("renders separate profile labels and compute capacity in Admin Assignments tab", async () => {
    const api = new CampusApiClient(async () => "tok");
    vi.spyOn(api, "listStudents").mockResolvedValue([
      {
        id: "s1",
        keycloak_sub: "sub-1",
        username: "alice",
        email: "alice@campus.edu",
        full_name: "Alice Student",
        role: "student",
        is_enabled: true,
        must_change_password: true,
        created_at: new Date().toISOString(),
        active_assignment_id: null,
        active_profile: null,
        active_assignment_expires_at: null,
        active_session_id: null,
        active_session_status: null,
      },
    ]);
    vi.spyOn(api, "listInventory").mockResolvedValue([]);
    vi.spyOn(api, "listProfiles").mockResolvedValue([
      {
        profile_name: "1g.23gb",
        mode: "SIMULATED",
        device_type: "NVIDIA B200 (Simulated MIG)",
        nominal_vram_gb: 23,
        compute_capacity: "1/7 SMs (1g)",
        is_simulated: true,
        total_count: 2,
        available_count: 2,
        reserved_count: 0,
        in_use_count: 0,
        offline_count: 0,
      },
    ]);
    vi.spyOn(api, "listAssignments").mockResolvedValue([]);
    vi.spyOn(api, "listSessions").mockResolvedValue([]);
    vi.spyOn(api, "listAuditLogs").mockResolvedValue([]);

    render(<AdminDashboard api={api} systemInfo={simSystemInfo} />);

    const assignTab = await screen.findByRole("button", { name: /Assignments/i });
    fireEvent.click(assignTab);

    await waitFor(() => {
      expect(screen.getByText("1/7 SMs (1g)")).toBeInTheDocument();
      expect(screen.getByText("23 GB")).toBeInTheDocument();
    });
  });

  it("computes identical RFC 7636 PKCE S256 challenge with or without crypto.subtle", async () => {
    const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
    const expected = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM";

    expect(await sha256Challenge(verifier)).toBe(expected);

    const originalCrypto = globalThis.crypto;
    vi.stubGlobal("crypto", { getRandomValues: originalCrypto.getRandomValues.bind(originalCrypto) });
    try {
      expect(await sha256Challenge(verifier)).toBe(expected);
      expect(sha256BytesFallback(new Uint8Array(0))[0]).toBe(0xe3);
    } finally {
      vi.stubGlobal("crypto", originalCrypto);
    }
  });
});
