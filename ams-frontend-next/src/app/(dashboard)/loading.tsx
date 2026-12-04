/**
 * Shown the moment a sidebar link is clicked, while the next section loads.
 * Mirrors the page chrome (topbar strip, page title, filter bar, table card)
 * so the switch is immediate and nothing jumps when the real page arrives.
 */
export default function DashboardSectionLoading() {
  return (
    <div className="route-loading" role="status" aria-live="polite">
      <span className="sr-only">Loading section...</span>
      <div className="route-loading-topbar" />
      <div className="page">
        <div className="route-loading-title" />
        <div className="route-loading-bar" />
        <div className="route-loading-card">
          {Array.from({ length: 6 }, (_, index) => (
            <div key={index} className="route-loading-row" style={{ animationDelay: `${index * 80}ms` }} />
          ))}
        </div>
      </div>
    </div>
  );
}
