import { createWebHistory, createRouter } from 'vue-router'

import Detail from '@/pages/Detail.vue'
import Full from '@/pages/Full.vue'

const router = createRouter({
    history: createWebHistory(__webpack_public_path__),
    routes: [
        { name: 'full', path: '/', component: Full },
        { name: 'detail', path: '/detail', component: Detail },
        { path: '/:pathMatch(.*)*', redirect: '/' },
    ],
})

export {
    router,
}
