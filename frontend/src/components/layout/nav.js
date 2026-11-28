// v2 nav destinations (SPEC.md "Navigation & UI standard"), in the final
// v2 order. Screens not yet built (Phase 17+) are placeholder routes only -
// they exist so the nav is structurally complete, per Phase 16's scope.
export const NAV_ITEMS = [
  { key: "dashboard", label: "Dashboard", icon: "\u{1F4CA}", roles: ["SUPERVISOR"] },
  { key: "scan", label: "Scan", icon: "\u{1F4F7}", roles: ["WORKER", "SUPERVISOR"] },
  { key: "review", label: "Review", icon: "\u{2705}", roles: ["WORKER", "SUPERVISOR"] },
  { key: "worklist", label: "Worklist", icon: "\u{1F4CB}", roles: ["WORKER", "SUPERVISOR"] },
  // Phase D1: the FSSAI dispatch-eligibility gate. Open to WORKER as well as
  // SUPERVISOR - a picker has to be able to check the case in their hand, and
  // gating it would just encourage skipping the check.
  { key: "dispatch", label: "Dispatch Gate", icon: "\u{1F6A6}", roles: ["WORKER", "SUPERVISOR"] },
  { key: "documents", label: "Documents", icon: "\u{1F4C4}", roles: ["SUPERVISOR"] },
  { key: "suppliers", label: "Suppliers", icon: "\u{1F69A}", roles: ["SUPERVISOR"] },
  // Phase D2a: complaint provenance. SUPERVISOR-only - investigating a
  // complaint and holding stock is a supervisor decision.
  { key: "rootcause", label: "Root Cause", icon: "\u{1F50E}", roles: ["SUPERVISOR"] },
  { key: "reports", label: "Reports", icon: "\u{1F9FE}", roles: ["SUPERVISOR"] },
  { key: "analytics", label: "Analytics", icon: "\u{1F4C8}", roles: ["SUPERVISOR"] },
  // Phase 25: not in CLAUDE.md's original nav list (written before this
  // phase was scoped in detail), but SPEC.md explicitly calls for a
  // dedicated Compliance/Ask screen - added here, SUPERVISOR-only, same
  // role-gating convention as every other admin-facing destination.
  { key: "compliance", label: "Compliance", icon: "\u{2696}\u{FE0F}", roles: ["SUPERVISOR"] },
  { key: "audit", label: "Audit Log", icon: "\u{1F553}", roles: ["SUPERVISOR"] },
];

export function navItemsForRole(role) {
  return NAV_ITEMS.filter((item) => item.roles.includes(role));
}
