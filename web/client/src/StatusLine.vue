<template>
    <div class="status-line">
        <span :class="dot(store.getters.connected)">●</span> car
        <span class="ml-2" :class="dot(store.getters.streaming)">●</span> camera
        <span v-if="battery" class="ml-2" :class="battery < LOW_BATTERY ? 'text-red-500 font-bold' : ''"
              title="battery voltage (2 Li-ion cells: 8.4 V full, below 7 V low)">{{ battery.toFixed(1) }} V</span>
        <span v-if="rssi !== null" class="ml-2" :class="wifi.class"
              :title="`Wi-Fi signal at the car: ${wifi.label} (good above ${WIFI_GOOD} dBm, weak below ${WIFI_WEAK} dBm: dropouts likely)`">Wi-Fi {{ rssi }} dBm</span>
        <span v-if="!store.state.backendReachable" class="ml-2 text-red-500">backend not reachable</span>
        <span v-else-if="error" class="ml-2 text-red-500" :title="error">{{ error }}</span>
    </div>
</template>

<script setup>
import { computed, ref, onMounted, onUnmounted } from 'vue'
import { useStore } from 'vuex'

const store = useStore()

const ERROR_SHOWN_MS = 8000
const LOW_BATTERY = 7.0  // V; the UNO firmware's own low-voltage threshold

const WIFI_GOOD = -60, WIFI_WEAK = -70  // dBm

const battery = computed(() => store.state.status && store.state.status.battery_v)
// only while the car is connected: the camera board may still answer when the car link is gone
const rssi = computed(() => {
    const b = store.state.board
    return b && typeof b.rssi === 'number' && store.getters.connected ? b.rssi : null
})
const wifi = computed(() => {
    if (rssi.value >= WIFI_GOOD) return { label: 'good', class: '' }
    if (rssi.value >= WIFI_WEAK) return { label: 'fair', class: 'text-yellow-500' }
    return { label: 'weak', class: 'text-red-500 font-bold' }
})
const now = ref(Date.now())
let timer = null
onMounted(() => { timer = setInterval(() => { now.value = Date.now() }, 1000) })
onUnmounted(() => clearInterval(timer))

const error = computed(() => {
    const e = store.state.error
    return e && now.value - e.time < ERROR_SHOWN_MS ? e.message : null
})

const dot = (ok) => (ok ? 'text-green-500' : 'text-gray-500')
</script>

<style scoped>
.status-line {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
</style>
