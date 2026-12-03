import '../assets/styles/main.scss';

import { createApp } from 'vue'
import axios from 'axios'
import { router } from '@/router.js'
import { store } from '@/store.js'

import App from '@/App.vue'

// a request that never returns (frozen tab, lost network) would otherwise stop the status polling for good
axios.defaults.timeout = 5000

createApp(App)
    .use(router)
    .use(store)
    .mount('#app')
