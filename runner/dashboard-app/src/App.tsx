import {QueryClientProvider} from "@tanstack/react-query";
import {useEffect, useState} from "react";
import {createHashRouter} from "react-router";
import {RouterProvider} from "react-router/dom";
import {makeClient} from "./api/queries";
import {useToken} from "./lib/session";
import {Login} from "./pages/Login";
import {routes} from "./routes";

export function App() {
  const signedIn = Boolean(useToken());
  const [client] = useState(makeClient);
  const [router] = useState(() => createHashRouter(routes));
  useEffect(() => {
    if (!signedIn) client.clear();
  }, [client, signedIn]);
  if (!signedIn) return <Login />;
  return <QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>;
}
