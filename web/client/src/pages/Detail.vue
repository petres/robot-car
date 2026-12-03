<template>
    <div class="container my-2 mx-auto max-w-md px-2">
        <div class="group text-xs">
            <div class="my-2 flex items-center">
                <button class="mr-2" @click="r.connect" :disabled="store.getters.connected">Connect</button>
                <button class="mr-2" @click="r.disconnect" :disabled="!store.getters.connected">Disconnect</button>
                <router-link to="/" class="ml-auto">full screen</router-link>
            </div>
            <status-line />
            <div v-if="status" class="mt-1 text-gray-500">
                driving: {{ status.moving ? 'yes' : 'no' }} · dead-man stops: {{ status.deadman_stops }}
            </div>
            <div v-if="board" class="mt-1 text-gray-500">
                camera board: up {{ uptime }} · last reset:
                <span :class="board.reset_reason === 'brownout' ? 'text-red-500 font-bold' : ''">{{ board.reset_reason }}</span>
                · Wi-Fi {{ board.rssi }} dBm · TX {{ board.tx_power_dbm }} dBm
            </div>
        </div>
        <div class="text-right">
            <img class="w-full min-h-80" src="/api/stream" alt="camera" />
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
            <div v-if="store.getters.servo" class="group">
                <div class="group-title">Camera servo (keys a / s):</div>
                <button @click="drive.servo('left')" class="mr-2 text-base">←</button>
                <button @click="drive.servoCenter()" class="mr-2 text-base">|</button>
                <button @click="drive.servo('right')" class="text-base">→</button>
            </div>
        </div>
        <div class="group">
            <div class="group-title">Sensors:</div>
            <button @click="r.send(md.get_ultra_value())" class="mr-2">Distance</button>
            <span class="text-xs">{{ distance }}</span>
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
import { ref, computed, onMounted, onUnmounted } from 'vue'
import axios from 'axios'
import { useStore } from 'vuex'

import JoystickControl from '@/JoystickControl.vue'
import StatusLine from '@/StatusLine.vue'
import { useDrive } from '@/drive.js'
import { MAX_SPEED } from '@/store.js'
import * as md from '@/messages.js'
import * as r from '@/robot.js'

const store = useStore()
const drive = useDrive()

const message = ref(`{
    "N": 106,
    "D1": 3
}`)

const speed = computed({
    get: () => store.state.speed,
    set: (v) => store.commit('setSpeed', v),
})

const status = computed(() => store.state.status)
const received = computed(() => (status.value ? [...status.value.received].reverse() : []))

// camera board status: a "brownout" reset means the battery voltage dropped too far
const board = ref(null)
let boardTimer = null
const pollBoard = () => axios.get('/api/board')
    .then((response) => { board.value = response.data.valid ? response.data : null })
    .catch(() => { board.value = null })
onMounted(() => {
    pollBoard()
    boardTimer = setInterval(pollBoard, 5000)
})
onUnmounted(() => clearInterval(boardTimer))

const uptime = computed(() => {
    const s = board.value ? board.value.uptime_s : 0
    return s < 120 ? `${s} s` : s < 7200 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`
})

// last reply to the distance request: {distance_<cm>}
const distance = computed(() => {
    const m = received.value.find((m) => m.message.startsWith('{distance_'))
    return m ? `${m.message.slice(10, -1)} cm` : ''
})
</script>
