import { navItemsForRole } from "./nav.js";

function NavButton({ item, active, onClick, badgeCount, variant }) {
  const isBottom = variant === "bottom";
  return (
    <button
      className={isBottom ? `bottom-tab ${active ? "bottom-tab--active" : ""}` : `nav-item ${active ? "nav-item--active" : ""}`}
      onClick={onClick}
    >
      <span className={isBottom ? "bottom-tab__icon" : "nav-item__icon"}>{item.icon}</span>
      <span className={isBottom ? "bottom-tab__label" : "nav-item__label"}>{item.label}</span>
      {badgeCount > 0 && <span className={isBottom ? "nav-badge" : "nav-badge nav-badge--sidebar"}>{badgeCount}</span>}
    </button>
  );
}

export default function AppShell({ role, activeTab, onTabChange, badgeCounts = {}, header, children }) {
  const items = navItemsForRole(role);

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">SafeShelf AI</div>
        <nav className="sidebar-nav">
          {items.map((item) => (
            <NavButton
              key={item.key}
              item={item}
              active={activeTab === item.key}
              onClick={() => onTabChange(item.key)}
              badgeCount={badgeCounts[item.key] || 0}
              variant="sidebar"
            />
          ))}
        </nav>
      </aside>

      <div className="app-shell__main">
        <div className="app-header">{header}</div>
        <div className="app-content">{children}</div>
      </div>

      <nav className="bottom-tabs">
        {items.map((item) => (
          <NavButton
            key={item.key}
            item={item}
            active={activeTab === item.key}
            onClick={() => onTabChange(item.key)}
            badgeCount={badgeCounts[item.key] || 0}
            variant="bottom"
          />
        ))}
      </nav>
    </div>
  );
}
