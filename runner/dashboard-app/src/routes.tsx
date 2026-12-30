import {Navigate, Outlet, type RouteObject, useParams, useRouteError} from "react-router";
import {useStatus} from "./api/queries";
import {Shell} from "./components/Shell";
import {Home} from "./pages/Home";
import {MetricsPage} from "./pages/Metrics";
import {NewTask} from "./pages/NewTask";
import {PrPage} from "./pages/Pr";
import {Prs} from "./pages/Prs";
import {Proposals} from "./pages/Proposals";
import {Settings} from "./pages/Settings";
import {TaskPage} from "./pages/Task";
import {TasksLayout} from "./pages/Tasks";

/** Pages that exist only while tasks live on this server. */
function LocalOnly() {
  const {data} = useStatus();
  if (!data) return null; // the shell says what is going on
  return data.store === "local" ? <Outlet /> : <Navigate to="/" replace />;
}

const NUMBER = /^\d{1,15}$/;
function TaskRoute() {
  const {n = ""} = useParams();
  return NUMBER.test(n) ? <TaskPage key={n} n={Number(n)} /> : <Navigate to="/tasks" replace />;
}
function PrRoute() {
  const {owner = "", repo = "", n = ""} = useParams();
  if (!NUMBER.test(n)) return <Navigate to="/prs" replace />;
  return <PrPage key={`${owner}/${repo}/${n}`} owner={owner} repo={repo} n={Number(n)} />;
}

function Broken() {
  const error = useRouteError();
  return (
    <main className="shell">
      <h1>This page broke</h1>
      <p className="error">{error instanceof Error ? error.message : "Unknown error"}</p>
      <div className="bar">
        <button type="button" className="primary" onClick={() => location.reload()}>Reload</button>
        <a href="#/">Home</a>
      </div>
    </main>
  );
}

export const routes: RouteObject[] = [{
  element: <Shell />,
  errorElement: <Broken />,
  children: [
    {path: "/", element: <Home />},
    {path: "/metrics", element: <MetricsPage />},
    {path: "/settings", element: <Settings />},
    {element: <LocalOnly />, children: [
      {element: <TasksLayout />, children: [
        {path: "/tasks", element: <p className="quiet">Choose a task.</p>},
        {path: "/task/:n", element: <TaskRoute />},
      ]},
      {path: "/proposals", element: <Proposals />},
      {path: "/prs", element: <Prs />},
      {path: "/pr/:owner/:repo/:n", element: <PrRoute />},
      {path: "/new", element: <NewTask />},
    ]},
    {path: "*", element: <Navigate to="/" replace />},
  ],
}];
