import {useMemo} from "react";
import {markdown} from "../lib/markdown";

export function Markdown({text}: {text: string}) {
  return useMemo(() => <div className="md">{markdown(text)}</div>, [text]);
}
