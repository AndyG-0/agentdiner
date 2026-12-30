import {type ReactNode, useState} from "react";
import {Link, NavLink, Outlet, ScrollRestoration, useLocation} from "react-router";
import {statusOf} from "../api/client";
import {useStatus} from "../api/queries";
import {clock} from "../lib/time";

const Icon = ({children}: {children: ReactNode}) =>
  <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"
    strokeLinejoin="round" aria-hidden="true">{children}</svg>;

/** `within`: the start of the addresses that belong to this page too. */
function Page({to, within, name, count = 0, about, children}: {
  to: string; within?: string; name: string; count?: number; about?: string; children: ReactNode;
}) {
  const {pathname} = useLocation();
  const current = pathname === to || (within !== undefined && pathname.startsWith(within));
  return (
    <Link to={to} aria-current={current ? "page" : undefined}>
      <Icon>{children}</Icon>
      <span>{name}</span>
      {count > 0 && <span className="badge" title={about}>{count}</span>}
    </Link>
  );
}

export function Shell() {
  const {data: status, isError, error, failureReason} = useStatus();
  const [build, setBuild] = useState(status?.build); // the server version this page came with
  if (!build && status) setBuild(status.build);

  const local = status?.store === "local";
  const prs = status?.prs ?? [];
  const needs = (status?.tasks?.needs.length ?? 0) + prs.filter((p) => p.group === "need").length;
  return (
    <div className={local ? "shell with-nav" : "shell"}>
      <header>
        <Link to="/" className="name">claude-queue</Link>
        <span className="quiet fresh">
          {status && (status.synced_at ? `GitHub synced ${clock(status.synced_at)}` : "Waiting for the first run")}
        </span>
        <NavLink to="/metrics" className="icon" aria-label="Metrics">
          <Icon><path d="M4 20h16M7 16v-5M12 16V5M17 16V9" /></Icon>
        </NavLink>
        <NavLink to="/settings" className="icon" aria-label="Settings">
          <Icon>
            <path d="M4 7h9M19 7h1M4 17h1M11 17h9" /><circle cx="16" cy="7" r="2.6" /><circle cx="8" cy="17" r="2.6" />
          </Icon>
        </NavLink>
      </header>
      {local && (
        <nav aria-label="Pages">
          <Page to="/" name="Home" count={(status.tasks?.unread.length ?? 0) + needs} about="New or needs you">
            <path d="M4 11 12 4l8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z" />
          </Page>
          <Page to="/tasks" within="/task/" name="Tasks"><path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01" /></Page>
          <Page to="/proposals" name="Proposals" count={status.tasks?.proposals ?? 0} about="Waiting for you">
            <path d="M9 18h6M10 21h4M8.5 15a6 6 0 1 1 7 0c-.6.5-.5 1-.5 1H9s.1-.5-.5-1z" />
          </Page>
          <Page to="/prs" within="/pr/" name="PRs" count={prs.filter((p) => p.group !== "testing").length} about="Waiting for you">
            <circle cx="6" cy="6" r="2.4" /><circle cx="6" cy="18" r="2.4" /><circle cx="18" cy="18" r="2.4" />
            <path d="M6 8.4v7.2M18 15.6V9a3 3 0 0 0-3-3h-3M14 3.5 11.5 6 14 8.5" />
          </Page>
          <Page to="/new" name="New"><path d="M12 5v14M5 12h14" /></Page>
        </nav>
      )}
      {isError && statusOf(error) !== 401 && <p className="banner" role="alert">
        {statusOf(error) > 0 ? error.message : "Can't reach the server."}
        {status ? " What you see may be out of date; trying again." : " Trying again."}
      </p>}
      {status && build && status.build !== build && <p className="banner new-version" role="status">
        The dashboard was updated.
        <button type="button" onClick={() => location.reload()}>Reload</button>
      </p>}
      {status?.store_problem && <p className="banner" role="alert">{status.store_problem}</p>}
      <main>
        {!status && !isError && <p className="quiet">{failureReason ? "Can't reach the server. Trying again." : "Loading…"}</p>}
        <Outlet />
      </main>
      <ScrollRestoration />
    </div>
  );
}
