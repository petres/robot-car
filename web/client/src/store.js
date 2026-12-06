import { createStore } from 'vuex'

import axios from 'axios'

const DEFAULT_SPEED = 120
const MAX_SPEED = 250

const storedSpeed = () => {
    const v = Number(localStorage.getItem('speed'))
    return v > 0 && v <= MAX_SPEED ? v : DEFAULT_SPEED
}

const store = createStore({
    devtools: false,
    state: () => ({
        config: null,
        status: null,
        board: null,  // camera board status: uptime, reset reason, Wi-Fi signal (rssi)
        backendReachable: true,
        error: null,
        speed: storedSpeed(),  // keyboard/button speed and joystick maximum
        scales: localStorage.getItem('scales') === '1',  // draw the agents' photo scales on the camera picture
    }),
    getters: {
        initialized(state) {
            return state.config !== null
        },
        connected(state) {
            return Boolean(state.status && state.status.is_alive)
        },
        streaming(state) {
            return Boolean(state.status && state.status.is_streaming)
        },
        stream(state) {
            const s = state.config.stream
            return `http://${state.config.host}:${s.port}/${s.path}`
        },
        // the car has a camera servo (config "servo")
        servo(state) {
            return Boolean(state.config && state.config.servo)
        },
        // the car's line sensor is connected (config "line_sensor", default true)
        lineSensor(state) {
            return !(state.config && state.config.line_sensor === false)
        },
    },
    mutations: {
        setConfig(state, config) {
            state.config = config
        },
        setStatus(state, status) {
            state.status = status
        },
        setBoard(state, board) {
            state.board = board
        },
        setBackendReachable(state, reachable) {
            state.backendReachable = reachable
        },
        setError(state, message) {
            state.error = message ? { message, time: Date.now() } : null
        },
        setScales(state, on) {
            state.scales = Boolean(on)
            localStorage.setItem('scales', on ? '1' : '0')
        },
        setSpeed(state, speed) {
            state.speed = Math.max(0, Math.min(MAX_SPEED, Math.round(speed)))
            localStorage.setItem('speed', state.speed)
        },
    },
    actions: {
        init({ commit, dispatch }) {
            return axios.get('/api/config')
                .then((response) => commit('setConfig', response.data))
                .catch((e) => {
                    commit('setBackendReachable', false)
                    setTimeout(() => dispatch('init'), 2000)
                })
        },
        pollBoard({ commit }) {
            return axios.get('/api/board')
                .then((response) => commit('setBoard', response.data.valid ? response.data : null))
                .catch(() => commit('setBoard', null))
        },
        pollStatus({ commit }) {
            return axios.get('/api/status')
                .then((response) => {
                    commit('setStatus', response.data)
                    commit('setBackendReachable', true)
                })
                .catch(() => {
                    commit('setStatus', null)
                    commit('setBackendReachable', false)
                })
        },
    },
})

export {
    store,
    MAX_SPEED,
}
