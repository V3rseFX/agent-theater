import type { EngineInterface, Register, SessionContextUsage, SessionCost, SessionRateLimit } from 'claude-code'

// Writes this session's usage to %USERPROFILE%\.claude\agent-theater\usage\<sessionId>.json for
// the Agent Theater app. It draws nothing.
//
// The numbers are Claude Code's own, the same the status line gets: `$.session.usage()` at
// session start, then every `session.measure`. Nothing is estimated. The file is written in
// place (no rename, so no process per reply); the app skips a file it cannot parse and keeps
// its last good reading.

export type UsageRecord = {
  sessionId: string
  updatedAt: number
  startedAt?: number
  context: { tokens?: number; window: number; percent?: number }
  rateLimits: { kind: string; percentUsed: number; resetsAt?: string }[]
  cost?: { usd: number }
}

export const toRecord = (
  sessionId: string,
  now: number,
  context: SessionContextUsage,
  rateLimits: readonly SessionRateLimit[],
  cost: SessionCost | undefined,
  startedAt?: number,
): UsageRecord => {
  const record: UsageRecord = {
    sessionId,
    updatedAt: now,
    context: { window: context.window },
    rateLimits: rateLimits
      .filter(limit => Number.isFinite(limit.percentUsed))
      .map(limit => (limit.resetsAt === undefined
        ? { kind: limit.kind, percentUsed: limit.percentUsed }
        : { kind: limit.kind, percentUsed: limit.percentUsed, resetsAt: limit.resetsAt })),
  }
  if (context.tokens !== undefined) record.context.tokens = context.tokens
  if (context.percent !== undefined) record.context.percent = context.percent
  if (cost !== undefined) record.cost = { usd: cost.usd }
  if (startedAt !== undefined) record.startedAt = startedAt

  return record
}

const isWindowsPath = (path: string): boolean => /^[A-Za-z]:/.test(path)

// Session ids are UUIDs; anything else is reduced to safe file-name characters.
export const usagePath = (home: string, sessionId: string): string => {
  const base = home.replace(/[\\/]+$/, '')
  const name = sessionId.replace(/[^A-Za-z0-9_-]/g, '_')
  if (!isWindowsPath(base)) return `${base}/.claude/agent-theater/usage/${name}.json`

  return `${base.replace(/\//g, '\\')}\\.claude\\agent-theater\\usage\\${name}.json`
}

// What one load of the module remembers. A reload starts it over, which costs one repeat write.
type Memory = {
  // The figures of the last write that landed (without updatedAt); the same are not written twice.
  last: string
  // The session's start, from $.session.usage() at session start.
  startedAt?: number
  // Writes run one at a time, in the order they were asked.
  queue: Promise<unknown>
}

const write = async (
  $: EngineInterface,
  memory: Memory,
  context: SessionContextUsage,
  rateLimits: readonly SessionRateLimit[],
  cost: SessionCost | undefined,
): Promise<void> => {
  const sessionId = await $.session.id()
  if (sessionId === '') return
  const home = (await $.env.get('USERPROFILE')) ?? (await $.env.get('HOME'))
  if (home === undefined || home === '') return

  const record = toRecord(sessionId, await $.clock.now(), context, rateLimits, cost, memory.startedAt)
  const key = JSON.stringify({ ...record, updatedAt: 0 })
  if (key === memory.last) return

  await $.fs.write(usagePath(home, sessionId), `${JSON.stringify(record)}\n`)
  memory.last = key
}

// Never throws: a failed write is a debug line, not a failed hook.
const publish = (
  $: EngineInterface,
  memory: Memory,
  context: SessionContextUsage,
  rateLimits: readonly SessionRateLimit[],
  cost: SessionCost | undefined,
): Promise<unknown> => {
  memory.queue = memory.queue
    .then(() => write($, memory, context, rateLimits, cost))
    .catch(error => $.ui.log(`agent-theater-usage: ${String(error)}`, { to: 'debug' }))

  return memory.queue
}

export const register: Register = on => {
  const memory: Memory = { last: '', queue: Promise.resolve() }

  on('session.start', async ($, e, next) => {
    const started = await next(e)
    const usage = await $.session.usage().catch(() => undefined)
    if (usage !== undefined) {
      memory.startedAt = usage.startedAt
      await publish($, memory, usage.context, usage.rateLimits, usage.cost)
    }

    return started
  })

  on('session.measure', async ($, e, next) => {
    const measured = await next(e)
    await publish($, memory, e.context, e.rateLimits, e.cost)

    return measured
  })
}
