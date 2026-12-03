<template>
    <div class="joystick-control">
        <div
            ref="joy"
            class="mx-auto"
            :style="`touch-action: none; user-select: none; position: relative; height: ${opts.outerSize}px; width: ${opts.outerSize}px`"
            @pointerdown="onDown"
            @pointermove="onMove"
            @pointerup="onEnd"
            @pointercancel="onEnd"
            @lostpointercapture="onEnd"
        >
            <div class="rounded-full border-4 joystick-ring" />
            <div class="rounded-full bg-red" :style="`position: absolute; left: ${center + offset.x}px; top: ${center + offset.y}px; height: ${opts.innerSize}px; width: ${opts.innerSize}px`"></div>
        </div>
    </div>
</template>

<script setup>
import { ref, computed } from "vue";

const opts = {
    innerSize: 40,
    outerSize: 250,
}

const emit = defineEmits(['status'])

const joy = ref()
const offset = ref({ x: 0, y: 0 })
let pointerId = null

const center = computed(() => opts.outerSize / 2 - opts.innerSize / 2)

// position relative to the centre, limited to the ring; emits pos x/y in -1..1 and length l in 0..1
const update = (e) => {
    const rect = joy.value.getBoundingClientRect()
    const s = opts.outerSize / 2
    let x = e.clientX - rect.left - s
    let y = e.clientY - rect.top - s
    let l = Math.hypot(x, y)
    if (l > s) {
        x = x / l * s
        y = y / l * s
        l = s
    }
    offset.value = { x, y }
    emit('status', { active: true, pos: { x: x / s, y: y / s, l: l / s } })
}

const onDown = (e) => {
    if (pointerId !== null || (e.pointerType === 'mouse' && e.button !== 0)) {
        return
    }
    pointerId = e.pointerId
    joy.value.setPointerCapture(e.pointerId)
    e.preventDefault()
    update(e)
}

const onMove = (e) => {
    if (e.pointerId === pointerId) {
        e.preventDefault()
        update(e)
    }
}

// pointerup, pointercancel (e.g. an incoming call) and a lost capture all end the drive
const onEnd = (e) => {
    if (e.pointerId === pointerId) {
        pointerId = null
        offset.value = { x: 0, y: 0 }
        emit('status', { active: false })
    }
}
</script>

<style scoped>
.joystick-ring {
    position: absolute;
    height: 100%;
    width: 100%;
    border-color: #EEEEEE22;
    background: conic-gradient(
        #FFFFFF11  22deg,
        #EEEEEE33  22deg  23deg,
        #FFFFFF11  23deg  67deg,
        #EEEEEE33  67deg  68deg,
        #FFFFFF11  68deg 112deg,
        #EEEEEE33 112deg 113deg,
        #FFFFFF11 113deg 157deg,
        #EEEEEE33 157deg 158deg,
        #FFFFFF11 158deg 202deg,
        #EEEEEE33 202deg 203deg,
        #FFFFFF11 203deg 247deg,
        #EEEEEE33 247deg 248deg,
        #FFFFFF11 248deg 292deg,
        #EEEEEE33 292deg 293deg,
        #FFFFFF11 293deg 337deg,
        #EEEEEE33 337deg 338deg,
        #FFFFFF11 338deg
    );
}
</style>
