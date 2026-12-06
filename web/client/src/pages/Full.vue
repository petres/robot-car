<template>
    <div class="bg-black h-screen overflow-hidden">
        <div class="flex h-screen">
            <camera-view :scales="store.state.scales" wrap-class="m-auto" img-class="max-w-full max-h-screen" />
        </div>
        <status-line class="fixed top-2 left-2 right-28 text-xs text-gray-300" />
        <div class="fixed top-2 right-2 text-xs text-gray-400">
            <a href="#" class="mr-2" :class="store.state.scales ? 'text-yellow-300' : ''"
                @click.prevent="store.commit('setScales', !store.state.scales)">scales</a>
            <router-link to="/detail">details</router-link>
        </div>
        <joystick-control @status="drive.joystick" class="fixed bottom-2 right-2" />
        <div v-if="store.getters.servo" class="fixed bottom-2 left-2">
            <button @click="drive.servo('left')" class="text-base bg-red mr-2">←</button>
            <button @click="drive.servoCenter()" class="text-base bg-red mr-2">|</button>
            <button @click="drive.servo('right')" class="text-base bg-red">→</button>
        </div>
    </div>
</template>

<script setup>
import { onMounted } from 'vue'
import { useStore } from 'vuex'

import CameraView from '@/CameraView.vue'
import JoystickControl from '@/JoystickControl.vue'
import StatusLine from '@/StatusLine.vue'
import { useDrive } from '@/drive.js'
import * as r from '@/robot.js'

const store = useStore()
const drive = useDrive({ windowKeys: true })

onMounted(() => {
    if (!store.getters.connected) {
        r.connect()
    }
})
</script>
