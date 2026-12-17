import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  { path: '/', redirect: '/market' },
  { path: '/market', name: 'market', meta: { title: '市场总览', icon: '◉' }, component: () => import('@/pages/MarketOverview.vue') },
  { path: '/scan', name: 'scan', meta: { title: '全市场扫描', icon: '◎' }, component: () => import('@/pages/MarketScan.vue') },
  { path: '/watchlist', name: 'watchlist', meta: { title: '我的自选', icon: '★' }, component: () => import('@/pages/WatchlistPage.vue') },
  { path: '/instrument/:instId', name: 'instrument', meta: { title: '币种详情', icon: '◈', hidden: true }, component: () => import('@/pages/InstrumentDetail.vue') },
  { path: '/ai', name: 'ai', meta: { title: 'AI 市场分析', icon: '✦' }, component: () => import('@/pages/AiAnalysis.vue') },
  { path: '/strategies', name: 'strategies', meta: { title: '策略实验室', icon: '⚗' }, component: () => import('@/pages/StrategyLab.vue') },
  { path: '/backtests', name: 'backtests', meta: { title: '回测中心', icon: '⏱' }, component: () => import('@/pages/BacktestCenter.vue') },
  { path: '/paper', name: 'paper', meta: { title: '模拟交易', icon: '▣' }, component: () => import('@/pages/PaperTrading.vue') },
  { path: '/journal', name: 'journal', meta: { title: '交易记录', icon: '☰' }, component: () => import('@/pages/TradeJournal.vue') },
  { path: '/risk', name: 'risk', meta: { title: '风控中心', icon: '⛨' }, component: () => import('@/pages/RiskCenter.vue') },
  { path: '/settings', name: 'settings', meta: { title: '系统设置', icon: '⚙' }, component: () => import('@/pages/SettingsPage.vue') },
  { path: '/:pathMatch(.*)*', redirect: '/market' },
]

export const router = createRouter({ history: createWebHistory(), routes })
router.afterEach((to) => {
  document.title = `${to.meta.title || '工作站'} · OKX AI 量化交易工作站`
})
export default router