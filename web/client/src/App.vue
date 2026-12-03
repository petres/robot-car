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

let timer = null
const poll = () => {
    store.dispatch('pollStatus').finally(() => {
        timer = setTimeout(poll, 2000)
    })
}

onMounted(() => {
    store.dispatch('init')
    poll()
})

onUnmounted(() => clearTimeout(timer))
</script>
