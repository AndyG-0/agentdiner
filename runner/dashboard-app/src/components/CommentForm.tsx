import {useDraft} from "../lib/drafts";

/** A text to send. It is kept on this device until `onSend` says that it arrived. */
export function CommentForm({draftKey, help, busy, chat, onSend}: {
  draftKey: string; help: string; busy: boolean; chat?: boolean; onSend: (text: string) => Promise<boolean>;
}) {
  const name = chat ? "Message" : "Comment";
  const [text, setText, drop] = useDraft(draftKey, "");
  return (
    <section className={chat ? "card write" : "card"}>
      <form onSubmit={(e) => {
        e.preventDefault();
        void onSend(text).then((sent) => sent && drop());
      }}>
        {!chat && <h2>Comment</h2>}
        <textarea rows={chat ? 2 : 4} required aria-label={name} placeholder={chat ? "Message" : undefined} value={text} readOnly={busy} onChange={(e) => setText(e.target.value)} />
        {help && <p className="quiet">{help}</p>}
        <div className="bar"><button className="primary" disabled={busy}>{chat ? "Send" : name}</button></div>
      </form>
    </section>
  );
}
