import {type FormEvent, useState} from "react";
import {request} from "../api/client";
import {useTitle} from "../lib/hooks";
import {setToken} from "../lib/session";

export function Login() {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useTitle("Sign in · claude-queue");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      setToken((await request("post", "/session", {body: {password}})).token);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <form className="login" onSubmit={(e) => void submit(e)}>
      <h1>claude-queue</h1>
      <input type="text" name="username" autoComplete="username" value="claude-queue" readOnly hidden />
      <label htmlFor="password">Password</label>
      <input id="password" type="password" autoComplete="current-password" required autoFocus value={password}
        onChange={(e) => setPassword(e.target.value)} />
      <button className="primary" disabled={busy}>Sign in</button>
      <p className="error" role="alert">{error}</p>
    </form>
  );
}
