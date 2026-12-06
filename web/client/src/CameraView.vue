<template>
    <div class="relative" :class="wrapClass">
        <img ref="img" class="block" :class="imgClass" src="/api/stream" alt="camera" />
        <svg v-if="scales && size" class="absolute inset-0 w-full h-full pointer-events-none"
            :viewBox="`0 0 ${size.w} ${size.h}`" preserveAspectRatio="none" :font-size="font"
            font-family="sans-serif" :stroke-width="line">
            <g stroke="#ffe600">
                <line v-for="t in degreeTicks" :key="'d' + t.deg" :x1="t.x" y1="0" :x2="t.x"
                    :y2="font * (t.major ? 0.9 : 0.45)" />
                <line :x1="size.w / 2" :y1="font * 2.3" :x2="size.w / 2" :y2="size.h - font" stroke-opacity="0.5"
                    :stroke-dasharray="`${font * 0.5} ${font * 0.5}`" />
                <line v-for="x in columns" :key="'c' + x" :x1="x" :y1="size.h" :x2="x" :y2="size.h - font * 0.5"
                    stroke-opacity="0.8" />
                <line v-for="y in rows" :key="'r' + y" x1="0" :y1="y" :x2="font * 0.5" :y2="y" stroke-opacity="0.8" />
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
// left edges, and a dashed centre line.
import { ref, computed, onMounted, onUnmounted } from 'vue'

import axios from 'axios'

const DEFAULT_FOV_DEG = 60  // as the server, when the config's "car" names no camera_fov_deg

defineProps({
    scales: { type: Boolean, default: false },
    imgClass: { type: String, default: '' },
    wrapClass: { type: String, default: '' },
})

const img = ref(null)
const size = ref(null)  // the stream picture's own size in pixels (changes with the resolution)
const fov = ref(DEFAULT_FOV_DEG)

let timer = null
const measure = () => {
    const el = img.value
    if (el && el.naturalWidth && (!size.value || size.value.w !== el.naturalWidth || size.value.h !== el.naturalHeight)) {
        size.value = { w: el.naturalWidth, h: el.naturalHeight }
    }
}

onMounted(() => {
    axios.get('/api/car')
        .then((response) => { fov.value = Number(response.data.camera_fov_deg) || DEFAULT_FOV_DEG })
        .catch(() => {})
    measure()
    timer = setInterval(measure, 1000)
})
onUnmounted(() => clearInterval(timer))

const font = computed(() => Math.max(11, size.value.w / 45))
const line = computed(() => Math.max(1, size.value.w / 400))

const degreeTicks = computed(() => {
    const w = size.value.w
    const half = fov.value / 2
    const focal = w / 2 / Math.tan((half * Math.PI) / 180)
    const ticks = []
    for (let deg = -Math.floor(half / 5) * 5; deg <= half; deg += 5) {
        const x = w / 2 + focal * Math.tan((deg * Math.PI) / 180)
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
</script>
