import axios from 'axios'

import { store } from '@/store.js'

// One id per page load; the server keeps commands of one client in order by `seq`
// and stops the car when the client that drives it stops pinging.
const client = Math.random().toString(36).slice(2, 10) + Date.now().toString(36)
let seq = 0

const call = (url, data, { quiet = false, timeout } = {}) =>
    axios.post(url, data, timeout ? { timeout } : {})
        .then((response) => {
            const r = response.data
            if (r && r.valid === false && !quiet) {
                store.commit('setError', r.error || `${url} failed`)
            }
            return r
        })
        .catch((e) => {
            if (!quiet) {
                store.commit('setError', `${url}: ${e.message}`)
            }
            return { valid: false, error: e.message }
        })

const connect = () =>
    // car and camera each get a few seconds to answer
    call('/api/connect', undefined, { timeout: 20000 }).then((r) => {
        if (r.camera && r.camera.valid === false) {
            store.commit('setError', `camera: ${r.camera.error}`)
        }
        store.dispatch('pollStatus')
        return r
    })

const disconnect = () => call('/api/disconnect').then((r) => {
    store.dispatch('pollStatus')
    return r
})

const send = (m) => {
    if (typeof m !== 'string') {
        m = JSON.stringify(m)
    }
    seq += 1
    return call('/api/send', { message: m, client, seq })
}

// errors of the 4 pings a second would drown everything else; the status poll reports a dead backend
const ping = () => call('/api/ping', { client }, { quiet: true })

export {
    connect,
    disconnect,
    send,
    ping,
}
