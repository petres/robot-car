<template>
    <div class="container my-2 mx-auto max-w-md px-2">
        <div class="group text-xs">
            <div class="my-2 flex items-center">
                <button class="mr-2" @click="r.connect" :disabled="store.getters.connected">Connect</button>
                <button class="mr-2" @click="r.disconnect" :disabled="!store.getters.connected">Disconnect</button>
                <label class="ml-auto mr-3"><input type="checkbox" v-model="scales" /> scales</label>
                <router-link to="/">full screen</router-link>
            </div>
            <status-line />
            <div v-if="status" class="mt-1 text-gray-500">
                driving: {{ status.moving ? 'yes' : 'no' }} · dead-man stops: {{ status.deadman_stops }}
            </div>
            <div v-if="settings" class="mt-1 text-gray-500">
                car settings:
                <span :class="settings.state === 'failed' ? 'text-red-500 font-bold' : ''">{{ settings.state }}</span>
                <span v-if="settings.errors && settings.errors.length"> ({{ settings.errors.join('; ') }})</span>
                <span v-if="settings.uno"> · gyro gain {{ settings.uno.gyro_gain }}, direction {{ settings.uno.gyro_sign }}{{
                    settings.uno.gyro_learning ? ' (learning)' : '' }} · straight Kp {{ settings.uno.straight_kp }} Ki {{
                    settings.uno.straight_ki }}</span>
                <span v-if="status.uno_restarts"> · UNO restarts: {{ status.uno_restarts }}</span>
            </div>
            <div v-if="board" class="mt-1 text-gray-500">
                camera board: up {{ uptime }} · last reset:
                <span :class="board.reset_reason === 'brownout' ? 'text-red-500 font-bold' : ''">{{ board.reset_reason }}</span>
                · Wi-Fi {{ board.rssi }} dBm · TX {{ board.tx_power_dbm }} dBm
                <span v-if="board.camera_ok === false" class="text-red-500 font-bold"> · camera sensor not found</span>
            </div>
        </div>
        <div class="text-right">
            <camera-view :scales="scales" img-class="w-full min-h-80" />
            <a class="text-xs" :href="store.getters.stream" target="_blank">{{ store.getters.stream }}</a>
        </div>
        <div id="controls" @keydown="drive.keydown" @keyup="drive.keyup" tabindex="0">
            <div class="group">
                <div class="group-title">Move (arrow keys when this box has focus):</div>
                <joystick-control class="mx-auto m-4 bg-black p-2" @status="drive.joystick" />
                <div class="buttons flex items-center">
                    <button @click="drive.move('forward')" class="mr-2 text-base">↑</button>
                    <button @click="drive.move('backward')" class="mr-2 text-base">↓</button>
                    <button @click="drive.move('left')" class="mr-2 text-base">←</button>
                    <button @click="drive.move('right')" class="mr-2 text-base">→</button>
                    <button @click="drive.stop()" class="mr-2 text-base">⏹</button>
                    <input v-model.number="speed" type="range" min="0" :max="MAX_SPEED" class="slider grow" />
                    <span class="ml-2 text-xs w-8 text-right">{{ speed }}</span>
                </div>
            </div>
        </div>
        <div class="group">
            <div class="group-title">Camera picture:</div>
            <label class="text-xs">JPEG quality
                <select id="quality" v-model.number="quality" @change="setQuality" class="ml-1 text-xs"
                        :disabled="quality === null">
                    <option v-for="q in QUALITIES" :key="q.value" :value="q.value">{{ q.label }}</option>
                    <option v-if="quality !== null && !QUALITIES.some((q) => q.value === quality)" :value="quality">
                        {{ quality }}</option>
                </select>
            </label>
            <span class="ml-2 text-xs text-gray-500">{{ qualityNote }}</span>
        </div>
        <div v-if="store.getters.lineSensor" class="group">
            <div class="group-title">Line sensor underneath:</div>
            <button @click="readLine" class="mr-2">Read</button>
            <span class="text-xs">{{ line }}</span>
        </div>
        <div class="group">
            <div class="group-title">Direct message:</div>
            <textarea v-model="message" class="p-1 w-full text-xs rounded border border-slate-800 border-solid min-h-20"></textarea>
            <button @click="r.send(message)">Send</button>
        </div>
        <div class="group text-xs">
            <div class="group-title">Received from the car:</div>
            <div v-if="!received.length" class="text-gray-500">nothing yet</div>
            <div v-for="m in received" :key="m.time + m.message" class="font-mono">
                {{ new Date(m.time * 1000).toLocaleTimeString() }} {{ m.message }}
            </div>
        </div>
    </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import axios from 'axios'
import { useStore } from 'vuex'

import CameraView from '@/CameraView.vue'
import JoystickControl from '@/JoystickControl.vue'
import StatusLine from '@/StatusLine.vue'
import { useDrive } from '@/drive.js'
import { MAX_SPEED } from '@/store.js'
import * as md from '@/messages.js'
import * as r from '@/robot.js'

const store = useStore()
const drive = useDrive()

const message = ref(`{
    "N": 21,
    "H": "range"
}`)

// JPEG quality of the camera board (lower = better picture, bigger frames); the server keeps a change until it
// restarts (for good: config stream.controls.quality)
const QUALITIES = [
    { value: 5, label: '5 (best, biggest)' },
    { value: 6, label: '6' },
    { value: 8, label: '8' },
    { value: 10, label: '10 (default)' },
    { value: 12, label: '12' },
    { value: 15, label: '15' },
    { value: 20, label: '20' },
    { value: 30, label: '30 (smallest, fastest)' },
]
const quality = ref(null)
const qualityNote = ref('')
const loadQuality = () => axios.get('/api/camera', { timeout: 5000 })
    .then((res) => { quality.value = res.data.quality ?? null; qualityNote.value = '' })
    .catch(() => { qualityNote.value = 'camera board not reachable' })
const setQuality = () => {
    qualityNote.value = 'setting…'
    axios.get('/api/camera', { params: { quality: quality.value }, timeout: 5000 })
        .then((res) => { quality.value = res.data.quality ?? quality.value; qualityNote.value = 'set' })
        .catch((e) => {
            qualityNote.value = `failed: ${(e.response && e.response.data && e.response.data.error) || e.message}`
            loadQuality()
        })
}
onMounted(loadQuality)

const speed = computed({
    get: () => store.state.speed,
    set: (v) => store.commit('setSpeed', v),
})

const scales = computed({
    get: () => store.state.scales,
    set: (v) => store.commit('setScales', v),
})

const status = computed(() => store.state.status)
const received = computed(() => (status.value ? [...status.value.received].reverse() : []))
// per-car UNO settings from the config, sent by the server after connecting and after a UNO restart
const settings = computed(() => {
    const s = status.value && status.value.uno_settings
    return s && s.state !== 'none' ? s : null
})

// camera board status (polled in App.vue): a "brownout" reset means the battery voltage dropped too far
const board = computed(() => store.state.board)

const uptime = computed(() => {
    const s = board.value ? board.value.uptime_s : 0
    return s < 120 ? `${s} s` : s < 7200 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`
})

// line sensor: replies {line_L_<value>} ... and {lifted_true|false}
const readLine = () => {
    md.LINE_SIDES.forEach((side) => r.send(md.read_line(side)))
    r.send(md.read_lifted())
}
const line = computed(() => {
    const last = (prefix) => {
        const m = received.value.find((m) => m.message.startsWith(`{${prefix}_`))
        return m ? m.message.slice(prefix.length + 2, -1) : null
    }
    const values = md.LINE_SIDES.map((side) => `${side} ${last(`line_${side}`) ?? '?'}`)
    const lifted = last('lifted')
    return lifted === null ? '' : `${values.join(' · ')} · ${lifted === 'true' ? 'lifted' : 'on the ground'}`
})
</script>
