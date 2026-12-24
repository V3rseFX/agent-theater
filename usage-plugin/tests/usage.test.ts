import { expect, mock, test } from 'claude-code/testing'
import type { On, SessionRateLimit, UsageUnit } from 'claude-code'

import { toRecord, usagePath } from '../hooks/register'

const FIVE: SessionRateLimit = { kind: 'five_hour', percentUsed: 23.5, resetsAt: '2026-11-11T08:00:00Z' }
const WEEK: SessionRateLimit = { kind: 'seven_day', percentUsed: 41, resetsAt: '2026-11-14T09:00:00Z' }
const HOME = 'C:\\Users\\test'
const SID = '00000000-0000-4000-8000-000000000001'
const FILE = `${HOME}\\.claude\\agent-theater\\usage\\${SID}.json`
const NOW = 1_700_000_000_000
const START = { cwd: '/', surface: 'terminal', isInteractive: true } as const
const CTX = { tokens: 300_000, window: 1_000_000, percent: 30 }

const measure = (context = CTX, usd = 1.25, changed: UsageUnit[] = ['context']) => ({
  context,
  rateLimits: [FIVE, WEEK],
  cost: { usd },
  changed,
})

// Stands in for the engine beneath the mod: records what it writes and answers usage().
const engine = (on: On) => {
  const writes: { path: string; text: string }[] = []
  mock.env(on, { USERPROFILE: HOME })
  mock.clock(on, { now: NOW })
  on('session.id', () => ({ value: SID }))
  on('session.start', (_$, e) => ({ cwd: e.cwd }))
  on('session.measure', (_$, e) => ({ changed: e.changed }))
  on('session.usage', () => ({
    value: { startedAt: 5, context: CTX, rateLimits: [FIVE, WEEK], cost: { usd: 1.25 } },
  }))
  on('fs.write', (_$, e) => {
    writes.push({ path: e.path, text: e.text })

    return { value: undefined }
  })

  return writes
}

test('usagePath puts the file under the user .claude folder, named by session', () => {
  expect(usagePath(HOME, SID)).toBe(FILE)
  expect(usagePath('/home/u/', 'a/b')).toBe('/home/u/.claude/agent-theater/usage/a_b.json')
})

test('toRecord keeps the engine figures and drops a window with no percentage', () => {
  const r = toRecord(SID, NOW, CTX, [FIVE, { kind: 'seven_day', percentUsed: Number.NaN }], { usd: 2 }, 5)
  expect(r).toEqual({
    sessionId: SID,
    updatedAt: NOW,
    startedAt: 5,
    context: { window: 1_000_000, tokens: 300_000, percent: 30 },
    rateLimits: [{ kind: 'five_hour', percentUsed: 23.5, resetsAt: '2026-11-11T08:00:00Z' }],
    cost: { usd: 2 },
  })
})

test('session start writes the session file with context, both plan windows and cost', async ($, on) => {
  const writes = engine(on)
  await $.session.start(START)
  expect(writes.length).toBe(1)
  expect(writes[0]!.path).toBe(FILE)
  const rec = JSON.parse(writes[0]!.text)
  expect(rec.sessionId).toBe(SID)
  expect(rec.context).toEqual({ window: 1_000_000, tokens: 300_000, percent: 30 })
  expect(rec.rateLimits.map((w: SessionRateLimit) => w.kind)).toEqual(['five_hour', 'seven_day'])
  expect(rec.cost).toEqual({ usd: 1.25 })
})

test('the same figures are not written twice; a moved figure is', async ($, on) => {
  const writes = engine(on)
  await $.session.start(START)
  await $.session.measure(measure())
  expect(writes.length).toBe(1)

  await $.session.measure(measure({ tokens: 310_000, window: 1_000_000, percent: 31 }, 1.4, ['context', 'cost']))
  expect(writes.length).toBe(2)
  expect(JSON.parse(writes[1]!.text).context.percent).toBe(31)
  expect(JSON.parse(writes[1]!.text).cost.usd).toBe(1.4)
})
