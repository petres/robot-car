<template>
    <router-view v-if="store.getters.initialized" />
    <div v-else class="p-4 text-xs">
        {{ store.state.backendReachable ? 'Loading …' : 'Backend not reachable, retrying …' }}
    </div>
</template>

<script setup>
import { onMounted, onUnmounted } from "vue";
import { useStore } from 'vuex'

const store = useStore()

let timer = null, boardTimer = null
const poll = () => {
    store.dispatch('pollStatus').finally(() => {
        timer = setTimeout(poll, 2000)
    })
}
// camera board (Wi-Fi signal, last reset): a request to the ESP32, so less often
const pollBoard = () => {
    store.dispatch('pollBoard').finally(() => {
        boardTimer = setTimeout(pollBoard, 5000)
    })
}

onMounted(() => {
    store.dispatch('init')
    poll()
    pollBoard()
})

onUnmounted(() => {
    clearTimeout(timer)
    clearTimeout(boardTimer)
})
</script>
