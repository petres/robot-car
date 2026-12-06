<template>
    <div class="relative" :class="wrapClass">
        <img ref="img" class="block" :class="imgClass" src="/api/stream" alt="camera" />
        <svg v-if="scales && size" class="absolute inset-0 w-full h-full pointer-events-none"
            :viewBox="`0 0 ${size.w} ${size.h}`" preserveAspectRatio="none" :font-size="font"
            font-family="sans-serif" :stroke-width="line">
            <g stroke="#ffe600">
                <line v-for="t in degreeTicks" :key="'d' + t.deg" :x1="t.x" y1="0" :x2="t.x"
                    :y2="font * (t.major ? 0.9 : 0.45)" />
                <line :x1="ahead" :y1="font * 2.3" :x2="ahead" :y2="size.h - font" stroke-opacity="0.5"
                    :stroke-dasharray="`${font * 0.5} ${font * 0.5}`" />
                <line v-for="x in columns" :key="'c' + x" :x1="x" :y1="size.h" :x2="x" :y2="size.h - font * 0.5"
                    stroke-opacity="0.8" />
                <line v-for="y in rows" :key="'r' + y" x1="0" :y1="y" :x2="font * 0.5" :y2="y" stroke-opacity="0.8" />
            </g>
            <g v-if="floor" stroke="#00d2ff">
                <line x1="0" :y1="floor.horizon" :x2="size.w" :y2="floor.horizon" stroke-opacity="0.45"
                    :stroke-dasharray="`${font * 0.4} ${font * 0.6}`" />
                <line v-for="(l, i) in floor.lines" :key="'t' + i" :x1="l[0]" :y1="l[1]" :x2="l[2]" :y2="l[3]"
                    stroke-opacity="0.75" :stroke-width="line + 1" />
                <line v-for="m in floor.marks" :key="'m' + m.d" :x1="Math.max(0, m.xl)" :y1="m.y"
                    :x2="Math.min(size.w, m.xr)" :y2="m.y" stroke-opacity="0.45" />
                <line v-for="m in floor.marks" :key="'mt' + m.d" :x1="size.w - font * 0.5" :y1="m.y" :x2="size.w"
                    :y2="m.y" />
            </g>
            <g v-if="floor" stroke="#ff78dc" stroke-opacity="0.6" fill="none">
                <polyline v-for="o in floor.outlines" :key="'o' + o.d"
                    :points="`${o.xl},${o.y} ${o.xl},${o.top} ${o.xr},${o.top} ${o.xr},${o.y}`" />
            </g>
            <g v-if="floor" fill="#00d2ff" stroke="#000" stroke-opacity="0.8" :stroke-width="Math.max(1, font / 6)"
                paint-order="stroke">
                <text v-for="m in floor.labels" :key="'ml' + m.d" :x="size.w - font * 0.6" :y="m.y"
                    text-anchor="end" dominant-baseline="middle">{{ m.d }} cm</text>
            </g>
            <g fill="#ffe600" stroke="#000" stroke-opacity="0.8" :stroke-width="Math.max(1, font / 6)"
                paint-order="stroke">
                <text v-for="t in degreeLabels" :key="'l' + t.deg" :x="t.x" :y="font" text-anchor="middle"
                    dominant-baseline="hanging">{{ t.text }}</text>
                <text v-for="x in columns" :key="'cl' + x" :x="x" :y="size.h - font * 0.6"
                    text-anchor="middle">{{ x }}</text>
                <text v-for="y in rows" :key="'rl' + y" :x="font * 0.6" :y="y"
                    dominant-baseline="middle">{{ y }}</text>
            </g>
        </svg>
    </div>
</template>

<script setup>
// The live camera picture, optionally with the same scales the server draws on photos for agents (grid=1):
// degrees from straight ahead along the top, pixel positions (of the stream's picture) along the bottom and
// left edges, a dashed centre line, and (with the car's width and camera height in the config) the floor in
// perspective: horizon, the car's track, floor distances in cm on the right (as server/overlay.py floor_view).
import { ref, computed, onMounted, onUnmounted } from 'vue'

import axios from 'axios'

const DEFAULT_FOV_DEG = 60  // as the server, when the config's "car" names no camera_fov_deg
const TRACK_FAR_CM = 300
const FLOOR_MARKS_CM = [10, 15, 20, 30, 50, 100]
const LABEL_ORDER_CM = [10, 20, 50, 100, 30, 15]
const OUTLINE_CM = [20, 50, 100]  // the car's cross-section drawn at these distances

defineProps({
    scales: { type: Boolean, default: false },
    imgClass: { type: String, default: '' },
    wrapClass: { type: String, default: '' },
})

const img = ref(null)
const size = ref(null)  // the stream picture's own size in pixels (changes with the resolution)
const fov = ref(DEFAULT_FOV_DEG)
const yaw = ref(0)  // degrees the camera points right of the car's heading
const car = ref(null)  // GET /api/car: sizes in cm, camera geometry

let timer = null
const measure = () => {
    const el = img.value
    if (el && el.naturalWidth && (!size.value || size.value.w !== el.naturalWidth || size.value.h !== el.naturalHeight)) {
        size.value = { w: el.naturalWidth, h: el.naturalHeight }
    }
}

onMounted(() => {
    axios.get('/api/car')
        .then((response) => {
            car.value = response.data
            fov.value = Number(response.data.camera_fov_deg) || DEFAULT_FOV_DEG
            yaw.value = Number(response.data.camera_yaw_deg) || 0
        })
        .catch(() => {})
    measure()
    timer = setInterval(measure, 1000)
})
onUnmounted(() => clearInterval(timer))

const font = computed(() => Math.max(11, size.value.w / 45))
const line = computed(() => Math.max(1, size.value.w / 400))

const rad = (deg) => (deg * Math.PI) / 180
const focal = computed(() => size.value.w / 2 / Math.tan(rad(fov.value / 2)))
// the column of a direction deg degrees right of the car's heading (as server/overlay.py column_at)
const columnAt = (deg) => size.value.w / 2 + focal.value * Math.tan(rad(deg - yaw.value))
const ahead = computed(() => columnAt(0))

const degreeTicks = computed(() => {
    const w = size.value.w
    const half = fov.value / 2
    const ticks = []
    for (let deg = Math.floor((yaw.value - half) / 5) * 5 - 5; deg <= yaw.value + half + 5; deg += 5) {
        const x = columnAt(deg)
        if (x >= 0 && x < w) {
            ticks.push({ deg, x, major: deg % 10 === 0 })
        }
    }
    return ticks
})
const degreeLabels = computed(() => degreeTicks.value
    .filter((t) => t.major && Math.abs(t.x - size.value.w / 2) < size.value.w / 2 - font.value)
    .map((t) => ({ ...t, text: t.deg ? `${t.deg > 0 ? '+' : '-'}${Math.abs(t.deg)}°` : '0°' })))

const steps = (length) => {
    const step = size.value.w <= 1000 ? 100 : 200
    const out = []
    for (let v = step; v < length; v += step) {
        out.push(v)
    }
    return out
}
const columns = computed(() => steps(size.value.w))
const rows = computed(() => steps(size.value.h))

const floor = computed(() => {
    const c = car.value
    if (!c || !c.width_cm || !c.camera_height_cm) {
        return null
    }
    const { w, h } = size.value
    const f = focal.value
    const camH = Number(c.camera_height_cm)
    const offset = Number(c.camera_offset_cm || 0)
    const left = -c.width_cm / 2 - offset
    const right = c.width_cm / 2 - offset
    const horizon = Number(c.camera_horizon ?? 0.5) * h
    const near = camH * f / (h - horizon)
    const column = (side, d) => columnAt(Math.atan2(side, d) * 180 / Math.PI)
    const lines = [left, right].map((side) => {
        let d0 = near
        let x0 = column(side, d0)
        if (x0 < 0 || x0 > w) {  // enters the picture through its side edge, farther away
            const edge = x0 < 0 ? 0 : w
            const slope = Math.tan(Math.atan((edge - w / 2) / f) + rad(yaw.value))
            d0 = slope && side / slope > near ? side / slope : near
            x0 = edge
        }
        return [x0, horizon + f * camH / d0, column(side, TRACK_FAR_CM), horizon + f * camH / TRACK_FAR_CM]
    })
    const marks = FLOOR_MARKS_CM.filter((d) => d > near)
        .map((d) => ({ d, y: horizon + f * camH / d, xl: column(left, d), xr: column(right, d) }))
    const labels = []
    LABEL_ORDER_CM.forEach((d) => {
        const m = marks.find((m) => m.d === d)
        if (m && m.y <= h - font.value * 1.4 && labels.every((o) => Math.abs(o.y - m.y) >= font.value)) {
            labels.push(m)
        }
    })
    const carH = Number(c.height_cm || 0)
    const outlines = carH ? marks.filter((m) => OUTLINE_CM.includes(m.d))
        .map((m) => ({ ...m, top: horizon - f * (carH - camH) / m.d })) : []
    return { horizon, lines, marks, labels, outlines }
})
</script>
