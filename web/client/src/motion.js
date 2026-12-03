// Turns "drive this way at this speed" into the commands sent to the car, gently:
// - speed rises by at most RAMP_STEP per TICK (soft start: smaller current peaks, which
//   otherwise can brown out the camera board)
// - a change that reverses a motor goes through stop and a short pause first
// - slowing down and stopping happen at once
// - the same command is not sent twice in a row
// - turning on the spot runs at SPIN_FACTOR of the speed
// No Vue here, so tests can run it with a fake clock.

export const TICK = 80            // ms between commands
export const RAMP_STEP = 20       // max speed increase per command: 0 -> 120 in ~0.5 s
export const REVERSE_PAUSE = 200  // ms standing still before a motor turns the other way
export const SPIN_FACTOR = 0.6    // turning on the spot (left/right) at this share of the speed:
                                  // the motors' biggest current draw, and easier to aim

// motor directions (left, right) per firmware direction (main/ApplicationFunctionSet_xxx0.cpp)
const MOTORS = {
    forward: [1, 1],
    leftForward: [1, 1],
    rightForward: [1, 1],
    backward: [-1, -1],
    leftBackward: [-1, -1],
    rightBackward: [-1, -1],
    left: [1, -1],
    right: [-1, 1],
}

export const reverses = (from, to) => {
    const a = MOTORS[from], b = MOTORS[to]
    return Boolean(a && b) && (a[0] !== b[0] || a[1] !== b[1])
}

export class Motion {
    // send(dir, speed) -> promise of the server's answer ({valid, ...})
    constructor(send, clock = {}) {
        this.send = send
        this.now = clock.now || (() => Date.now())
        this.setTimer = clock.setTimer || ((f, ms) => setTimeout(f, ms))
        this.clearTimer = clock.clearTimer || ((t) => clearTimeout(t))
        this.target = { dir: 'stop', speed: 0 }
        this.current = { dir: 'stop', speed: 0 }  // what the car was last told
        this.lastKey = null
        this.lastSentAt = -Infinity
        this.pauseUntil = 0
        this.timer = null
    }

    get moving() {
        return this.current.speed > 0 || this.target.speed > 0
    }

    drive(dir, speed) {
        if (dir === 'left' || dir === 'right') {
            speed *= SPIN_FACTOR
        }
        speed = Math.max(0, Math.round(speed))
        this.target = dir === 'stop' || speed === 0 ? { dir: 'stop', speed: 0 } : { dir, speed }
        this.step()
    }

    stop() {
        this.drive('stop', 0)
    }

    cancel() {
        if (this.timer !== null) {
            this.clearTimer(this.timer)
            this.timer = null
        }
    }

    step() {
        this.cancel()
        const t = this.target, c = this.current, now = this.now()
        if (t.dir === 'stop') {
            this.emit('stop', 0, now)
            return
        }
        if (c.speed > 0 && reverses(c.dir, t.dir)) {
            this.emit('stop', 0, now)
            this.pauseUntil = now + REVERSE_PAUSE
            this.later(REVERSE_PAUSE)
            return
        }
        const wait = Math.max(this.pauseUntil - now, this.lastSentAt + TICK - now)
        if (wait > 0) {
            this.later(wait)
            return
        }
        const speed = Math.min(t.speed, c.speed + RAMP_STEP)
        this.emit(t.dir, speed, now)
        if (speed < t.speed) {
            this.later(TICK)
        }
    }

    later(ms) {
        this.timer = this.setTimer(() => {
            this.timer = null
            this.step()
        }, ms)
    }

    emit(dir, speed, now) {
        this.current = { dir, speed }
        const key = `${dir}:${speed}`
        if (key === this.lastKey) {
            return
        }
        this.lastKey = key
        this.lastSentAt = now
        Promise.resolve(this.send(dir, speed)).then((res) => {
            // not delivered: allow the same command again
            if ((!res || res.valid === false) && this.lastKey === key) {
                this.lastKey = null
            }
        })
    }
}
