import type {ReactNode} from "react";
import {Link} from "react-router";

const PAGE = /^#(\/task\/\d+|\/pr\/[\w.-]+\/[\w.-]+\/\d+)$/;

/** The only way a link from the server gets on a page: to a task or PR here, or to a website. Anything else is text. */
export function SafeLink({url, children}: {url: string | null | undefined; children?: ReactNode}) {
  const page = PAGE.exec(url ?? "")?.[1];
  if (page) return <Link to={page}>{children}</Link>;
  if (url && /^https?:\/\//.test(url)) return <a href={url} target="_blank" rel="noopener noreferrer">{children}</a>;
  return <>{children}</>;
}
