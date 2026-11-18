import { Plugin } from "@opencode/plugin"
import { appendFileSync, existsSync, mkdirSync } from "node:fs"
import { homedir, tmpdir } from "node:os"
import { join } from "node:path"
import { execFile } from "node:child_process"

/**
 * brain.autopersist — jaminan memori lintas sesi (lihat ADR:
 * vault/decisions/2026-10-23-auto-persist-memori-brain-dijamin-plugin-opencode-bukan-niat.md)
 *
 * 1. session.hook("prompt") -> journal JSONL ke storage/journal/<sessionID>.jsonl
 *    sebelum prompt diadmit, jadi intent tidak hilang walau sesi crash.
 * 2. Event "session.idle"    -> baca transcript via ctx.session.context,
 *    jalankan `brain checkpoint save session_<sessionID>` tanpa campur tangan model.
 * 3. core/checkpoint.py otomatis memirror checkpoint ke FTS5 (kategori checkpoint).
 *
 * Kegagalan apapun HANYA dicatat ke storage/logs/autopersist.log dan tidak
 * pernah memblokir sesi.
 */

const ROOT = process.env.BRAIN_ROOT?.trim() || join(homedir(), "brain-workspace")
const STORAGE = join(ROOT, "storage")
const JOURNAL = join(STORAGE, "journal")
const LOGS = join(STORAGE, "logs")
const LOG = join(LOGS, "autopersist.log")
const EVENT_LOG = join(LOGS, "autopersist-events.log")
const BRAIN = join(ROOT, "brain.py")
const PY =
  process.env.BRAIN_PYTHON?.trim() ||
  (process.env.PREFIX ? join(process.env.PREFIX, "bin", "python3") : "python3")

const DISABLED = !existsSync(BRAIN)

let eventLines = 0

function log(line: string): void {
  try {
    mkdirSync(LOGS, { recursive: true })
    appendFileSync(LOG, `[${new Date().toISOString()}] ${line}\n`)
  } catch {
    /* never throw into OpenCode */
  }
}

function appendJournal(sessionID: string, record: Record<string, unknown>): void {
  mkdirSync(JOURNAL, { recursive: true })
  appendFileSync(join(JOURNAL, `${sessionID}.jsonl`), JSON.stringify(record) + "\n")
}

/** content bisa berupa string, array parts, atau objek -> teks polos. */
function textOf(msg: unknown): string {
  const content = (msg as { content?: unknown })?.content
  if (typeof content === "string") return content
  if (Array.isArray(content)) {
    return content
      .map((part) => {
        if (typeof part === "string") return part
        const p = part as { text?: unknown; content?: unknown }
        if (typeof p?.text === "string") return p.text
        if (typeof p?.content === "string") return p.content
        return ""
      })
      .join(" ")
  }
  if (content && typeof content === "object") {
    const t = (content as { text?: unknown }).text
    if (typeof t === "string") return t
  }
  return ""
}

function pickSessionID(event: unknown): string | undefined {
  const e = event as Record<string, unknown>
  if (!e || typeof e !== "object") return undefined
  for (const key of ["sessionID", "sessionId", "sid"]) {
    const v = e[key]
    if (typeof v === "string" && v.startsWith("ses_")) return v
  }
  for (const key of ["payload", "event", "data", "properties"]) {
    const nested = e[key]
    if (nested && typeof nested === "object") {
      const found = pickSessionID(nested)
      if (found) return found
    }
  }
  const id = e["id"]
  if (typeof id === "string" && id.startsWith("ses_")) return id
  return undefined
}

export default Plugin.define({
  id: "brain.autopersist",
  async setup(ctx) {
    if (DISABLED) {
      log(`disabled: brain.py tidak ditemukan di ${BRAIN}`)
      return
    }
    try {
      mkdirSync(JOURNAL, { recursive: true })
      mkdirSync(LOGS, { recursive: true })
    } catch (e) {
      log(`mkdir gagal: ${String(e)}`)
    }

    // ── 1. journal intent user SEBELUM prompt masuk model ──────────────
    await ctx.session.hook("prompt", (event) => {
      try {
        appendJournal(event.sessionID, {
          ts: new Date().toISOString(),
          kind: "user",
          text: event.prompt.text,
        })
      } catch (e) {
        log(`journal prompt gagal session=${event.sessionID}: ${String(e)}`)
      }
    })

    // ── 2. checkpoint otomatis saat sesi idle ──────────────────────────
    const flushedAt = new Map<string, number>()
    const flush = async (sessionID: string): Promise<void> => {
      const last = flushedAt.get(sessionID) ?? 0
      if (Date.now() - last < 10_000) return // debounce
      flushedAt.set(sessionID, Date.now())
      try {
        const messages = await ctx.session.context({ sessionID })
        const list: unknown[] = Array.isArray(messages)
          ? messages
          : ((messages as { data?: unknown[] })?.data ?? [])

        let goal = ""
        let done = ""
        for (const msg of list) {
          const type = (msg as { type?: string })?.type
          if (type === "user") {
            const text = textOf(msg).trim()
            if (text) goal = text
          } else if (type === "assistant") {
            const text = textOf(msg).trim()
            if (text) done = text
          }
        }
        goal = goal.slice(0, 300) || "(sesi tanpa prompt)"
        done = done.slice(0, 600)
        const next = `Resume dari sesi ${sessionID} — auto-checkpoint ${new Date().toISOString()}`

        execFile(
          PY,
          [
            BRAIN,
            "checkpoint",
            "save",
            `session_${sessionID}`,
            "--goal",
            goal,
            "--done",
            done,
            "--next",
            next,
            "--files",
            "",
          ],
          { cwd: ROOT, timeout: 20_000 },
          (err) => {
            if (err) {
              log(`checkpoint gagal session=${sessionID}: ${err.message}`)
              return
            }
            try {
              appendJournal(sessionID, {
                ts: new Date().toISOString(),
                kind: "flush",
                text: `goal=session :: ${goal.slice(0, 160)}`,
              })
            } catch (e) {
              log(`journal flush gagal session=${sessionID}: ${String(e)}`)
            }
          },
        )
      } catch (e) {
        log(`flush gagal session=${sessionID}: ${String(e)}`)
      }
    }

    // ── 3. sumber kepercayaan: event session.idle ──────────────────────
    const controller = new AbortController()
    void (async () => {
      try {
        for await (const raw of ctx.event.subscribe({ signal: controller.signal })) {
          try {
            const parsed: unknown =
              typeof raw === "string" ? JSON.parse(raw) : ((raw as { event?: unknown })?.event ?? raw)
            const envelope = raw as { type?: unknown } | string
            const type =
              typeof envelope === "object" && typeof envelope?.type === "string"
                ? envelope.type
                : ((parsed as { type?: unknown })?.type as string | undefined)

            if (eventLines < 120) {
              eventLines++
              try {
                mkdirSync(LOGS, { recursive: true })
                appendFileSync(
                  EVENT_LOG,
                  `[${new Date().toISOString()}] type=${type ?? "?"} keys=${
                    parsed && typeof parsed === "object" ? Object.keys(parsed).join("|") : typeof parsed
                  }\n`,
                )
              } catch {
                /* best effort */
              }
            }

            if (type === "session.idle" || type === "idle") {
              const sid = pickSessionID(parsed) ?? pickSessionID(raw)
              if (sid) void flush(sid)
            }
          } catch (e) {
            log(`event handler gagal: ${String(e)}`)
          }
        }
      } catch (e) {
        log(`event stream selesai: ${String(e)}`)
      }
    })()

    log(`active root=${ROOT} python=${PY}`)
    return () => controller.abort()
  },
})