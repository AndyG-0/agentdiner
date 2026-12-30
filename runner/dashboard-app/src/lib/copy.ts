/** Put text on the clipboard. navigator.clipboard doesn't exist on an HTTP page, so this selects a hidden field instead. */
export function copyText(text: string): boolean {
  const before = document.activeElement;
  const box = document.createElement("textarea");
  box.value = text;
  box.readOnly = true; // no keyboard on a phone
  box.style.cssText = "position:fixed;top:0;left:0;opacity:0;font-size:16px";
  document.body.append(box);
  try {
    box.focus({preventScroll: true});
    box.setSelectionRange(0, text.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    box.remove();
    if (before instanceof HTMLElement) before.focus({preventScroll: true});
  }
}
