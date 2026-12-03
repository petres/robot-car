// Driving logic shared by the pages: joystick, keyboard, keepalive and safety stops.
import { onMounted, onUnmounted } from 'vue'
import { useStore } from 'vuex'

import * as md from '@/messages.js'
import * as r from '@/robot.js'
import { Motion } from '@/motion.js'

const PING_INTERVAL = 250     // ms; the server stops the car after deadman_ms without one
const JOYSTICK_DEAD_ZONE = 0.1  // fraction of the radius around the centre that means "stop"

const MOVE_KEYS = {
    ArrowUp: 'forward',
    ArrowDown: 'backward',
    ArrowLeft: 'left',
    ArrowRight: 'right',
}
const SERVO_KEYS = {
    a: 'left',
    s: 'right',
}

const capitalize = (s) => s.charAt(0).toUpperCase() + s.slice(1)

// joystick position (x, y in -1..1, y down; l = length 0..1) -> firmware direction
const joystickDirection = (pos) => {
    const angle = Math.atan2(pos.x, -pos.y)  // 0 = up, clockwise positive
    const fb = Math.abs(angle) < Math.PI / 2 ? 'forward' : 'backward'
    const rl = angle > 0 ? 'right' : 'left'
    const sector = Math.round(Math.abs(angle) / (Math.PI / 4))  // 0..4
    if (sector === 0 || sector === 4) {
        return fb
    }
    if (sector === 2) {
        return rl
    }
    return `${rl}${capitalize(fb)}`
}

// held arrow keys -> direction (two keys give a diagonal), or null
const keysDirection = (pressed) => {
    const up = pressed.has('ArrowUp'), down = pressed.has('ArrowDown')
    const left = pressed.has('ArrowLeft'), right = pressed.has('ArrowRight')
    const fb = up && !down ? 'forward' : down && !up ? 'backward' : null
    const rl = left && !right ? 'left' : right && !left ? 'right' : null
    if (fb && rl) {
        return `${rl}${capitalize(fb)}`
    }
    return fb || rl
}

const isTyping = (e) => ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName) || e.target.isContentEditable

// windowKeys: listen to the keyboard on the whole page (otherwise bind keydown/keyup yourself)
export function useDrive({ windowKeys = false } = {}) {
    const store = useStore()
    const pressed = new Set()
    let pingTimer = null

    // ramps, reversals and de-duplication: see motion.js
    const motion = new Motion((dir, speed) => r.send(md.rocker_move(dir, speed)))

    const move = (dir, speed = store.state.speed) => motion.drive(dir, speed)

    const stop = () => {
        pressed.clear()
        motion.stop()
    }

    const stopIfMoving = () => {
        if (motion.moving || pressed.size) {
            stop()
        }
    }

    const servo = (dir) => r.send(md.move_cam_servo(dir))
    const servoCenter = () => r.send(md.set_cam_servo(90))

    const joystick = (status) => {
        if (!status.active) {
            stop()
            return
        }
        if (status.pos.l < JOYSTICK_DEAD_ZONE) {
            motion.stop()
            return
        }
        motion.drive(joystickDirection(status.pos), status.pos.l * store.state.speed)
    }

    const keydown = (e) => {
        if (isTyping(e) || e.ctrlKey || e.altKey || e.metaKey) {
            return
        }
        if (e.key in MOVE_KEYS) {
            e.preventDefault()
            if (!pressed.has(e.key)) {
                pressed.add(e.key)
                move(keysDirection(pressed) || 'stop')
            }
        } else if (e.key.toLowerCase() in SERVO_KEYS && !e.repeat && store.getters.servo) {
            servo(SERVO_KEYS[e.key.toLowerCase()])
        }
    }

    const keyup = (e) => {
        if (e.key in MOVE_KEYS && pressed.has(e.key)) {
            e.preventDefault()
            pressed.delete(e.key)
            const dir = keysDirection(pressed)
            if (dir) {
                move(dir)
            } else {
                stop()
            }
        }
    }

    // a key released while the page has no focus never sends keyup
    const onVisibility = () => {
        if (document.hidden) {
            stopIfMoving()
        }
    }

    onMounted(() => {
        window.addEventListener('blur', stopIfMoving)
        document.addEventListener('visibilitychange', onVisibility)
        if (windowKeys) {
            window.addEventListener('keydown', keydown)
            window.addEventListener('keyup', keyup)
        }
        pingTimer = setInterval(() => {
            if (!document.hidden) {
                r.ping()
            }
        }, PING_INTERVAL)
    })

    onUnmounted(() => {
        window.removeEventListener('blur', stopIfMoving)
        document.removeEventListener('visibilitychange', onVisibility)
        window.removeEventListener('keydown', keydown)
        window.removeEventListener('keyup', keyup)
        clearInterval(pingTimer)
        stopIfMoving()
    })

    return { joystick, keydown, keyup, move, stop, servo, servoCenter }
}

export { joystickDirection, keysDirection }
