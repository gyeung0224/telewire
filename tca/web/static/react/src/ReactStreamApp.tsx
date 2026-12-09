import { useEffect, useMemo, useReducer, useRef, useState } from "react";

const MAX_ROWS = 3000; // max rows to keep in memory, old rows will be dropped when new rows come in

export type Row = {
  id: string;
  folder?: string | null;
  date_utc: string;
  fresh_ts?: string | null;
  chat_title?: string | null;
  text_original?: string | null;
  text_translated?: string | null;
  link?: string | null;
};

// for memory of rows showing
type State = {
    byId: Record<string, Row>; //string is the id, something like row-id-1
    order: string[];
};

// for creating action components
type Action =
    | { type: "init"; rows: Row[] } // type here is just a key name
    | { type: "merge"; rows: Row[] };

// ---------------
// --- helpers ---
// ---------------

function formatLondonTime(dateStr?: string | null): string {
  if (!dateStr) return "";
  const cleanStr = dateStr.endsWith("Z") || dateStr.includes("+") ? dateStr: `${dateStr} Z`;
  const date = new Date(cleanStr);
  if (isNaN(date.getTime())) return dateStr.replace("T", " ").slice(0, 19);
  const formatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/London",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  });
  const parts = formatter.formatToParts(date);
  const get = (type: string) => parts.find((p) => p.type === type)?.value || "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}:${get("second")}`;
}

// get row, return the fresh time stamp or the date
function sortKey(r: Row): string {
    return (r.date_utc || "");
}

// whatever the state is, when there is init/merge action request, get the rows and fold them to the state to make a new state
function reducer(state: State, action: Action): State {
    const incoming = action.rows || []; // action.rows is a set of rows
    if (incoming.length === 0) return state; // if no incoming, the memory is just as is

    const byId = { ...state.byId }; //byId is a record of id and row
    const seen = new Set(state.order);

    for (const r of incoming) {
        if (!r?.id) continue; //if there is no r id just leave the whole thing
        byId[r.id] = r;
        seen.add(r.id);
    }

    // rebuild order from existing + new, then sort by sortkey
    // sortKey is defined above as the time
    const allIds = Array.from(seen);
    allIds.sort((a,b) => sortKey(byId[b]).localeCompare(sortKey(byId[a]))); // if b is newer(larger), then localeCompare returns positive, then b first, a second
    // trim to max rows, and remove from byId as well
    if (allIds.length > MAX_ROWS) {
      const idsToRemove = allIds.splice(MAX_ROWS);
      for (const id of idsToRemove) {
        delete byId[id];
      }
    }
    return { byId, order: allIds};
}

// just lowercase and trim the string
function normalise(s: string): string {
    return (s || "").toLowerCase().trim();
}

function matchesQuery(r: Row, q: string): boolean {
    if (!q) return true;
    const hay = normalise(
        [
            r.folder,
            r.chat_title,
            r.text_translated,
            r.text_original,
            r.link,
            r.date_utc,
        ]
            .filter(Boolean)
            .join(" ") // joining to make string first because search also search stuff inside one string
    );
    return hay.includes(q);
}

export default function ReactStreamApp() {
    const [query, setQuery] = useState("");
    const [err, setErr] = useState<string | null>(null);

    const [state, dispatch] = useReducer(reducer, { byId: {}, order: [] });

    // ----------------------------------------------
    // --- session-only read state functionalilty ---
    // ----------------------------------------------

    const [readIds, setReadIds] = useState<Set<string>>(() => new Set());
    const rowEls = useRef(new Map<string, HTMLDivElement>()); // the sring is the id, the HTML element is the <div class="row">…</div> in the DOM

    // helper which takes id and return a function of (el) (the function has no name), which is used in return div ref
    // the div ref then calls this function with el
    // if there is el, set the rowEls map with id and el; else delete the id from the map
    const setRowEl = (id: string) => (el: HTMLDivElement | null) => {
      if (el) rowEls.current.set(id, el);
      else rowEls.current.delete(id);
      console.log ("[DBG] setRowEl", id, el);
    };

    // helper to mark a row as read by id and store it in readIds set
    const markRead = (id: string) => {
      setReadIds((prev) => {
        const next = new Set(prev);
        next.add(id);
        return next;
      });
    };

    // initial load
    useEffect(() => {
        (async () => {
            try {
                const rsp = await fetch("/rows.json?limit=300"); //return initial rows as json. note that the limit here is for initial load only
                const data = await rsp.json();
                dispatch({ type: "init", rows: data.rows || [] });
            } catch (e: any) {
              setErr(String(e?.message || e));
            }
        })();
    }, []);


    // create another useEffect for readability
    useEffect(() => {
      const es = new EventSource("/stream.json");

      // clears the UI error if the connection comes back
      es.onopen = () => setErr(null);

      es.addEventListener("rows", (ev: MessageEvent) => {
        // ref: stream/json yield msg: yield f"event: rows\ndata: {json.dumps(payload)}\n\n"; and payload = {"rows": serialised_rows, "cursor": cursor}
        try {
          const data = JSON.parse(ev.data);
          dispatch({ type: "merge", rows: data.rows || [] });
        } catch (e: any) {
          setErr("Bad stream payload: " + String(e?.message || e));
        }
      });

      es.onerror = () => {
        setErr("Stream disconnected.");
      }

      return () => es.close();
    }, []);

    const q = normalise(query);

    // whenever state or q changes, return filteredRows
    const filteredRows = useMemo(() => {
      const out: Row[] = []; //Row is a type defined above
      for (const id of state.order) { // state is defined above as byId and order; order is an array of string ids
        const r = state.byId[id]; // r is the row
        if (r && matchesQuery(r, q)) out.push(r);
      }
      return out;
    }, [state, q]);

    return (
      <>
      {/* do not change the above to <div> otherwise the search box will appear left to the main content */}
        <div className = "card">
          <div className = "meta row-head">
            <strong>Search</strong>
          </div>

        <input
          type="search"
          placeholder="Search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />

        {err ? (
          <div className="row">
            <div className="meta">
              <small style={{ color: "#b00" }}>{err}</small>
            </div>
          </div>
        ) : null}        
      </div>

      <div className="card rows">
        {filteredRows.map((r) => {
          const text = (r.text_translated || r.text_original || "").trim();
          const isRead = readIds.has(r.id);

          return (
            <div
              className={"row" + (isRead ? " row-read" : "")}
              key={r.id}
              ref={setRowEl(r.id)}
              data-rowid={r.id}
              onClick={() => {
                markRead(r.id);
              }}
            >
            {/* note that you can't use key as data-rowid, because key is react internal only */}
              <div className="meta row-head">
                <div>
                  <small className="badge">{r.folder || "—"}</small>{" "}
                  <strong>{r.chat_title || "Unknown"}</strong>
                </div>
                <small>{formatLondonTime(r.date_utc || r.fresh_ts)}</small>
              </div>

              <div style={{ marginTop: ".35rem" }}>{text}</div>

              {r.link ? (
                <div className="meta" style={{ marginTop: ".35rem" }}>
                  <small>
                    <a href={r.link} target="_blank" rel="noreferrer">
                      Open
                    </a>
                  </small>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>
    </>
  );
}