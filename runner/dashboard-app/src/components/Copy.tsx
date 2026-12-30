import {useEffect, useState} from "react";
import {copyText} from "../lib/copy";

/** A button that copies a text and says so for a moment. `what` tells a screen reader which one it is. */
export function Copy({text, label = "Copy", what}: {text: () => string; label?: string; what?: string}) {
  const [said, setSaid] = useState("");
  useEffect(() => {
    if (!said) return;
    const timer = setTimeout(() => setSaid(""), 2000);
    return () => clearTimeout(timer);
  }, [said]);
  return (
    <button type="button" className="link copy" aria-label={said || what} onClick={() => setSaid(copyText(text()) ? "Copied" : "Not copied")}>
      <span aria-live="polite">{said || label}</span>
    </button>
  );
}
