// Unit tests of client/src/motion.js with a fake clock. usage (from web/): pixi run test-motion
import { Motion, TICK, RAMP_STEP, REVERSE_PAUSE, SPIN_FACTOR, reverses } from '../client/src/motion.js'

const failures = []
const check = (name, ok, detail = '') => {
    console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? `  [${detail}]` : ''}`)
    if (!ok) failures.push(name)
}

// fake clock: timers run when time is advanced
const makeClock = () => {
    let t = 1000, id = 0
    const timers = new Map()
    return {
        now: () => t,
        setTimer: (f, ms) => { id += 1; timers.set(id, { at: t + ms, f }); return id },
        clearTimer: (i) => timers.delete(i),
        advance(ms) {
            const end = t + ms
            for (;;) {
                const next = [...timers.entries()].sort((a, b) => a[1].at - b[1].at)[0]
                if (!next || next[1].at > end) break
                timers.delete(next[0])
                t = next[1].at
                next[1].f()
            }
            t = end
        },
    }
}

const setup = (answer = { valid: true }) => {
    const clock = makeClock()
    const sent = []
    const m = new Motion((dir, speed) => {
        sent.push({ t: clock.now(), dir, speed })
        return Promise.resolve(typeof answer === 'function' ? answer() : answer)
    }, clock)
    return { clock, sent, m }
}
const fmt = (sent) => sent.map((s) => `${s.dir}:${s.speed}`).join(' ')
const flush = () => new Promise((r) => setTimeout(r, 0))

{
    const { clock, sent, m } = setup()
    m.drive('forward', 120)
    clock.advance(2000)
    check('soft start: 0 -> 120 in steps of RAMP_STEP every TICK',
        fmt(sent) === 'forward:20 forward:40 forward:60 forward:80 forward:100 forward:120'
        && sent.every((s, i) => i === 0 || s.t - sent[i - 1].t === TICK), fmt(sent))
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 120)
    clock.advance(1000)
    sent.length = 0
    m.drive('forward', 50)
    clock.advance(TICK)
    m.stop()
    check('slowing down and stopping without ramp', fmt(sent) === 'forward:50 stop:0', fmt(sent))
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 120)
    clock.advance(1000)
    sent.length = 0
    const t0 = clock.now()
    m.drive('backward', 120)
    clock.advance(1000)
    check('reversal: stop at once, pause, then soft start the other way',
        sent[0].dir === 'stop' && sent[0].t === t0 && sent[1].dir === 'backward' && sent[1].speed === RAMP_STEP
        && sent[1].t - t0 >= REVERSE_PAUSE && sent.at(-1).speed === 120, fmt(sent))
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 120)
    clock.advance(1000)
    sent.length = 0
    m.drive('leftForward', 120)
    clock.advance(1000)
    check('forward -> leftForward keeps speed (no motor reverses)', fmt(sent) === 'leftForward:120', fmt(sent))
    sent.length = 0
    m.drive('left', 120)
    clock.advance(1000)
    check('leftForward -> left (spin) goes through stop', sent[0].dir === 'stop' && sent[1].speed === RAMP_STEP, fmt(sent))
}

{
    check('reverses(): motors per direction', reverses('forward', 'backward') && reverses('left', 'right')
        && reverses('forward', 'right') && !reverses('forward', 'rightForward') && !reverses('backward', 'leftBackward')
        && !reverses('stop', 'backward'))
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 60)
    clock.advance(1000)
    const n = sent.length
    for (let i = 0; i < 20; i++) {
        m.drive('forward', 60)
        clock.advance(10)
    }
    m.stop(); m.stop(); m.stop()
    check('no repeated identical commands', sent.length === n + 1 && sent.at(-1).dir === 'stop', fmt(sent.slice(n - 1)))
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 20)
    // joystick events within the same tick: only the latest goes out, once the tick is over
    clock.advance(10)
    m.drive('rightForward', 20)
    clock.advance(10)
    m.drive('leftForward', 20)
    clock.advance(TICK)
    check('several updates within a tick: latest one wins', fmt(sent) === 'forward:20 leftForward:20', fmt(sent))
}

{
    let ok = false
    const { clock, sent, m } = setup(() => ({ valid: ok }))
    m.stop()
    await flush()
    m.stop()
    await flush()
    check('undelivered command is sent again', sent.length === 2, fmt(sent))
    ok = true
    m.stop()
    await flush()
    m.stop()
    check('delivered command is not repeated', sent.length === 3, fmt(sent))
    clock.advance(0)
}

{
    const { clock, sent, m } = setup()
    m.drive('forward', 120)
    clock.advance(TICK)
    m.stop()
    clock.advance(2000)
    check('stop cancels the running ramp', fmt(sent) === 'forward:20 forward:40 stop:0', fmt(sent))
    check('not moving after stop', !m.moving)
}

{
    const { clock, sent, m } = setup()
    m.drive('left', 120)
    clock.advance(2000)
    check('spinning on the spot at SPIN_FACTOR of the speed', sent.at(-1).speed === Math.round(120 * SPIN_FACTOR)
        && sent.every((s) => s.dir === 'left'), fmt(sent))
}

console.log(failures.length ? `\nFAILED: ${failures.join(', ')}` : '\nALL PASSED')
process.exit(failures.length ? 1 : 0)
