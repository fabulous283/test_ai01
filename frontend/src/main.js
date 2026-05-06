import { createApp, computed, nextTick, onMounted, ref, watch } from 'vue'
import { marked } from 'marked'
import hljs from 'highlight.js'
import mermaid from 'mermaid'
import 'highlight.js/styles/github-dark.css'
import {
  Bot,
  CheckCircle2,
  Code2,
  Database,
  Download,
  FileSearch,
  Github,
  Loader2,
  MessageSquareText,
  RefreshCw,
  Send,
  Sparkles,
  TerminalSquare
} from 'lucide-vue-next'
import './styles.css'

const API = import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8000'

mermaid.initialize({
  startOnLoad: false,
  theme: 'dark',
  securityLevel: 'loose',
  flowchart: { curve: 'basis' },
  themeVariables: {
    background: '#0d171a',
    primaryColor: '#102125',
    primaryTextColor: '#eef8f7',
    primaryBorderColor: '#66e3d3',
    lineColor: '#66e3d3',
    secondaryColor: '#16272d',
    tertiaryColor: '#081315'
  }
})

marked.setOptions({
  highlight(code, lang) {
    if (lang === 'mermaid') return code
    const language = hljs.getLanguage(lang) ? lang : 'plaintext'
    return hljs.highlight(code, { language }).value
  }
})

function decodeHtml(value) {
  const textarea = document.createElement('textarea')
  textarea.innerHTML = value
  return textarea.value
}

function renderMarkdown(markdown) {
  return marked.parse(markdown || '').replace(
    /<pre><code class="language-mermaid">([\s\S]*?)<\/code><\/pre>/g,
    (_, code) => `<div class="mermaid">${decodeHtml(code)}</div>`
  )
}

function safeFileName(value) {
  return (value || 'project-helper-report')
    .replace(/^https?:\/\//, '')
    .replace(/\.git$/, '')
    .replace(/[\\/:*?"<>|]+/g, '-')
    .replace(/-+/g, '-')
}

function buildMermaid(summary) {
  const stack = summary?.tech_stack?.length ? summary.tech_stack.slice(0, 4).join(' / ') : '识别技术栈'
  const entry = summary?.entrypoints?.length ? summary.entrypoints.slice(0, 3).join('\\n') : '入口文件 / README'
  const files = summary?.file_count ?? 0
  return `\`\`\`mermaid
flowchart TD
  A["用户提交 GitHub 仓库"] --> B["FastAPI 创建分析任务"]
  B --> C["Git 克隆或更新仓库"]
  C --> D["扫描目录与源码文件 (${files} 个文件)"]
  D --> E["识别技术栈：${stack}"]
  E --> F["定位入口：${entry}"]
  F --> G["DeepSeek / 本地兜底生成报告"]
  G --> H["SQLite 缓存分析结果"]
  H --> I["Vue 前端渲染 Markdown + Mermaid"]
  I --> J["源码问答 Agent"]
  J --> K["list_files / read_file / search_code"]
  K --> L["流式回答用户问题"]
\`\`\``
}

function ensureMermaid(markdown, summary) {
  if (!markdown) return ''
  if (/```mermaid[\s\S]*?```/.test(markdown)) return markdown
  return `${markdown.trim()}

## Mermaid 流程图

${buildMermaid(summary)}
`
}

const App = {
  components: {
    Bot,
    CheckCircle2,
    Code2,
    Database,
    Download,
    FileSearch,
    Github,
    Loader2,
    MessageSquareText,
    RefreshCw,
    Send,
    Sparkles,
    TerminalSquare
  },
  setup() {
    const repoUrl = ref('https://github.com/tiangolo/fastapi')
    const force = ref(false)
    const busy = ref(false)
    const project = ref(null)
    const progress = ref({ stage: 'idle', message: '等待输入仓库地址', percent: 0 })
    const report = ref('')
    const projects = ref([])
    const question = ref('')
    const answer = ref('')
    const chatBusy = ref(false)
    const toolEvents = ref([])
    const error = ref('')

    const summary = computed(() => {
      if (!project.value?.summary_json) return null
      try {
        return JSON.parse(project.value.summary_json)
      } catch {
        return null
      }
    })
    const reportWithDiagram = computed(() => ensureMermaid(report.value, summary.value))
    const renderedReport = computed(() => renderMarkdown(reportWithDiagram.value))
    const renderedAnswer = computed(() => renderMarkdown(answer.value || ''))
    const canChat = computed(() => project.value?.status === 'completed')
    const canExport = computed(() => Boolean(reportWithDiagram.value))

    async function renderMermaidDiagrams() {
      await nextTick()
      try {
        await mermaid.run({ querySelector: '.report-panel .mermaid' })
      } catch (err) {
        console.warn('Mermaid render failed:', err)
      }
    }

    watch(renderedReport, renderMermaidDiagrams)
    onMounted(renderMermaidDiagrams)

    async function loadProjects() {
      const res = await fetch(`${API}/api/projects`)
      projects.value = await res.json()
    }

    async function refreshProject(id) {
      const res = await fetch(`${API}/api/projects/${id}`)
      project.value = await res.json()
      report.value = project.value.report || ''
      if (project.value.repo_url) {
        repoUrl.value = project.value.repo_url.replace(/\.git$/, '')
      }
      error.value = ''
      if (!busy.value && project.value.status === 'completed') {
        progress.value = { stage: 'done', message: '已加载缓存报告', percent: 100 }
      }
      await renderMermaidDiagrams()
    }

    async function analyze() {
      error.value = ''
      busy.value = true
      answer.value = ''
      toolEvents.value = []
      progress.value = { stage: 'submit', message: '提交分析任务', percent: 2 }
      try {
        const res = await fetch(`${API}/api/analyze`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ repo_url: repoUrl.value, force: force.value })
        })
        if (!res.ok) throw new Error((await res.json()).detail || '分析请求失败')
        const data = await res.json()
        await refreshProject(data.project_id)
        if (data.cached) {
          progress.value = { stage: 'done', message: '命中缓存，已加载报告', percent: 100 }
          busy.value = false
          return
        }
        await listenProgress(data.project_id)
        await refreshProject(data.project_id)
        await loadProjects()
      } catch (err) {
        error.value = err.message
        progress.value = { stage: 'error', message: err.message || '分析请求失败', percent: 0 }
      } finally {
        busy.value = false
      }
    }

    function listenProgress(projectId) {
      return new Promise((resolve) => {
        const source = new EventSource(`${API}/api/projects/${projectId}/events`)
        source.onmessage = async (event) => {
          const data = JSON.parse(event.data)
          progress.value = data
          if (data.stage === 'done' || data.stage === 'error') {
            source.close()
            resolve()
          }
        }
        source.onerror = () => {
          source.close()
          resolve()
        }
      })
    }

    async function ask() {
      if (!question.value.trim() || !canChat.value) return
      answer.value = ''
      toolEvents.value = []
      chatBusy.value = true
      const currentQuestion = question.value
      question.value = ''
      try {
        const res = await fetch(`${API}/api/projects/${project.value.id}/chat/stream`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ question: currentQuestion })
        })
        if (!res.ok) throw new Error((await res.json()).detail || '问答失败')
        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const parts = buffer.split('\n\n')
          buffer = parts.pop()
          for (const part of parts) {
            const line = part.split('\n').find((item) => item.startsWith('data: '))
            if (!line) continue
            const data = JSON.parse(line.slice(6))
            if (data.type === 'token') answer.value += data.content
            if (data.type === 'tool' || data.type === 'status') toolEvents.value.push(data.content)
            await nextTick()
          }
        }
      } catch (err) {
        answer.value = `> ${err.message}`
      } finally {
        chatBusy.value = false
      }
    }

    function exportReport() {
      if (!reportWithDiagram.value) return
      const name = project.value?.repo_name?.replace('__', '-') || safeFileName(repoUrl.value)
      const blob = new Blob([reportWithDiagram.value], { type: 'text/markdown;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${safeFileName(name)}-analysis.md`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    }

    loadProjects().catch(() => {})

    return {
      repoUrl,
      force,
      busy,
      project,
      progress,
      report,
      projects,
      question,
      answer,
      chatBusy,
      toolEvents,
      error,
      renderedReport,
      renderedAnswer,
      canChat,
      canExport,
      summary,
      analyze,
      ask,
      exportReport,
      refreshProject
    }
  },
  template: `
    <main class="shell">
      <section class="topbar" aria-label="应用概览">
        <div class="brand">
          <div class="brand-mark"><Code2 :size="24" /></div>
          <div>
            <p class="eyebrow">Project Learning Assistant</p>
            <h1>project-helper</h1>
          </div>
        </div>
        <div class="status-pill" :class="{ active: busy || chatBusy }">
          <Loader2 v-if="busy || chatBusy" :size="18" class="spin" />
          <CheckCircle2 v-else :size="18" />
          <span>{{ busy ? '分析中' : chatBusy ? '回答中' : '就绪' }}</span>
        </div>
      </section>

      <section class="workspace">
        <aside class="control-panel">
          <div class="panel-section">
            <label for="repo">GitHub 仓库地址</label>
            <div class="input-row">
              <Github :size="19" />
              <input id="repo" v-model="repoUrl" type="url" placeholder="https://github.com/owner/repo" @keydown.enter="analyze" />
            </div>
            <label class="check-row">
              <input v-model="force" type="checkbox" />
              <span>强制重新分析</span>
            </label>
            <button class="primary" :disabled="busy" @click="analyze">
              <Loader2 v-if="busy" :size="18" class="spin" />
              <FileSearch v-else :size="18" />
              <span>{{ busy ? '正在分析' : '开始读项目' }}</span>
            </button>
            <p v-if="error" class="error" role="alert">{{ error }}</p>
          </div>

          <div class="progress-box">
            <div class="progress-head">
              <span>{{ progress.message }}</span>
              <strong>{{ progress.percent || 0 }}%</strong>
            </div>
            <div class="bar"><i :style="{ width: (progress.percent || 0) + '%' }"></i></div>
            <small>{{ progress.stage }}</small>
          </div>

          <div v-if="summary" class="metrics" aria-label="项目统计">
            <div><Database :size="18" /><span>{{ summary.file_count }} 文件</span></div>
            <div><TerminalSquare :size="18" /><span>{{ summary.tech_stack?.slice(0, 3).join(' / ') }}</span></div>
          </div>

          <div class="history">
            <div class="section-title">
              <Sparkles :size="18" />
              <span>缓存项目</span>
            </div>
            <button v-for="item in projects" :key="item.id" class="history-item" @click="refreshProject(item.id)">
              <span>{{ item.repo_name.replace('__', '/') }}</span>
              <small>{{ item.status }}</small>
            </button>
          </div>
        </aside>

        <section class="report-panel">
          <div class="panel-title">
            <div>
              <p class="eyebrow">Readable Source Report</p>
              <h2>项目分析报告</h2>
            </div>
            <div class="title-actions">
              <button class="icon-button" :disabled="!canExport" aria-label="导出报告" title="导出 Markdown 报告" @click="exportReport">
                <Download :size="18" />
              </button>
              <button class="icon-button" :disabled="!project" aria-label="刷新报告" title="刷新报告" @click="refreshProject(project.id)">
                <RefreshCw :size="18" />
              </button>
            </div>
          </div>
          <article v-if="report" class="markdown" v-html="renderedReport"></article>
          <div v-else class="empty-state">
            <FileSearch :size="44" />
            <p>输入 GitHub 地址后，我会把源码拆成目录、模块、数据流和阅读路线。</p>
          </div>
        </section>

        <aside class="chat-panel">
          <div class="panel-title compact">
            <div>
              <p class="eyebrow">Agent Q&A</p>
              <h2>源码问答</h2>
            </div>
            <Bot :size="22" />
          </div>

          <div class="tool-feed" aria-live="polite">
            <div v-for="(item, index) in toolEvents" :key="index" class="tool-event">{{ item }}</div>
          </div>

          <article v-if="answer" class="answer markdown" v-html="renderedAnswer"></article>
          <div v-else class="empty-chat">
            <MessageSquareText :size="38" />
            <p>分析完成后可以问：“从启动入口讲起”、“鉴权逻辑在哪”、“核心模块怎么协作”。</p>
          </div>

          <form class="ask-box" @submit.prevent="ask">
            <label for="question">向源码提问</label>
            <textarea id="question" v-model="question" :disabled="!canChat || chatBusy" rows="4" placeholder="这个项目的请求处理流程是什么？"></textarea>
            <button class="primary" :disabled="!canChat || chatBusy || !question.trim()">
              <Loader2 v-if="chatBusy" :size="18" class="spin" />
              <Send v-else :size="18" />
              <span>发送</span>
            </button>
          </form>
        </aside>
      </section>
    </main>
  `
}

createApp(App).mount('#app')
