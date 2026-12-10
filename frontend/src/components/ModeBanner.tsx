import type { SystemInfo } from "../types";

export function ModeBanner({ systemInfo }: { systemInfo: SystemInfo }) {
  const bannerClass =
    systemInfo.gpu_mode === "SIMULATED"
      ? "mode-banner sim"
      : systemInfo.gpu_mode === "SPARK"
        ? "mode-banner spark"
        : "mode-banner b200";

  const badgeClass =
    systemInfo.gpu_mode === "SIMULATED"
      ? "badge badge-warn"
      : systemInfo.gpu_mode === "SPARK"
        ? "badge badge-info"
        : "badge badge-ok";

  return (
    <div className={bannerClass} role="status">
      <span className={badgeClass}>{systemInfo.mode_label}</span>
      <span>{systemInfo.isolation_notice}</span>
    </div>
  );
}
