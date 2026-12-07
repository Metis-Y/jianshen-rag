<script setup>
import { shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import api from './api.js'

const navigation = [
  { name: 'home', label: '首页' },
  { name: 'chat', label: '问答' },
  { name: 'records', label: '记录' },
  { name: 'documents', label: '资料' }
]

const route = useRoute()
const router = useRouter()
const account = shallowRef(null)

function logout() {
  localStorage.removeItem('token')
  account.value = null
  router.replace({ name: 'login' })
}

// 首页复用应用的账号查询。回到首页时也会读取刚修改的目标和忌口。
watch(() => route.name, async (name, _, onCleanup) => {
  if (!name || name === 'login' || !localStorage.getItem('token')) return

  let current = true
  onCleanup(() => { current = false })
  try {
    const user = await api.get('/auth/me')
    if (current) account.value = user
  } catch {
    if (current) logout()
  }
}, { immediate: true })
</script>

<template>
  <div class="app-shell">
    <nav v-if="route.name && route.name !== 'login'" class="app-nav" aria-label="主导航">
      <RouterLink
        v-for="item in navigation"
        :key="item.name"
        :to="{ name: item.name }"
        class="nav-item"
      >
        {{ item.label }}
      </RouterLink>
      <button class="nav-item logout" type="button" @click="logout">退出登录</button>
    </nav>
    <RouterView v-slot="{ Component }">
      <component :is="Component" v-bind="route.name === 'home' ? { account } : {}" />
    </RouterView>
  </div>
</template>

<style scoped>
.app-shell {
  --app-gutter: clamp(14px, 3vw, 48px);
  display: flex;
  min-height: 100vh;
  min-height: 100dvh;
  flex-direction: column;
}

.app-nav {
  display: flex;
  min-height: 56px;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  padding: 6px var(--app-gutter);
  background: #fff;
  border-bottom: 1px solid #e0e6ef;
}

.nav-item {
  padding: 8px 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #475569;
  font: inherit;
  font-size: 14px;
  line-height: 20px;
  text-decoration: none;
  white-space: nowrap;
}

.nav-item:hover,
.router-link-exact-active {
  background: #eaf2fc;
  color: #194b81;
}

.router-link-exact-active {
  font-weight: 600;
}

.logout {
  cursor: pointer;
}
</style>
