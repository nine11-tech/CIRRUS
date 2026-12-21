import type { ReactNode } from "react";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <header className="site-header">
        <div className="page-width">
          <h1>CIRRUS</h1>
        </div>
      </header>
      <main className="page-width main-content" id="main-content" tabIndex={-1}>
        {children}
      </main>
    </>
  );
}
