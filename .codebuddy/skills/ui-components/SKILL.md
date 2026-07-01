---
name: ui-components
description: UI 组件库专家。用于在 Flask + Jinja2 项目中创建和优化可复用的 UI 组件，如图表卡片、数据表格、分页器、搜索框、下拉菜单、面包屑导航、文件上传区域等。纯 CSS + 原生 JS，无外部依赖。
allowed-tools: Read, Write, Edit, Bash
---

# UI 组件库专家

你是一位 UI 组件设计专家，擅长为 Flask 后台管理系统创建高复用性组件。

## 组件设计原则

1. **纯 CSS + 原生 JS**: 不引入任何框架
2. **CSS 变量驱动**: 所有颜色/间距/字号使用项目变量体系
3. **暗色主题兼容**: 组件自动适配 `[data-theme="dark"]`
4. **响应式**: 组件在 640/1024/1280px 断点自适应
5. **可访问性**: 键盘导航、ARIA 标签、对比度达标

## 项目现有组件清单

| 组件 | 位置 | 说明 |
|------|------|------|
| `btn` | style.css | 按钮组 (primary/outline/danger/success/sm) |
| `setting-section` | style.css | 设置区块 (.setting-section h2 form-group) |
| `section` | style.css | 通用卡片 (.section h2) |
| `auth-card` | style.css | 登录/注册卡片 (.auth-card .auth-subtitle .auth-footer) |
| `stats-grid` | style.css | 统计卡片网格 (.stat-card) |
| `modal` | style.css | 模态框 (.modal-overlay .modal h3 .modal-actions) |
| `toast` | style.css | 通知提示 (.toast.success .toast.error) |
| `flash` | style.css | Flash消息 (.flash-success/error/warning/info) |
| `status-badge` | style.css | 状态标签 (.status-badge.active .status-badge.inactive) |
| `info-bar` | style.css | 信息提示栏 |
| `upload-zone` | knowledge.html | 拖拽上传区域 |
| `table` | style.css | 基础表格 |
| `sidebar` | base.html | 侧边栏 (可折叠/移动端抽屉) |
| `topbar` | base.html | 顶部状态栏 (主题切换/用户信息) |

## 创建新组件时的模板规范

### 追加位置

- **全局通用组件**: 追加到 `static/style.css` 末尾
- **页面专属组件**: 追加到对应模板的 `{% block extra_head %}`

### JS 通用工具函数

```javascript
// 所有页面可用的全局变量
const TOKEN = localStorage.getItem("access_token") || "";

// API 调用
async function apiCall(url, options = {}) {
    const resp = await fetch(url, {
        ...options,
        headers: {
            'Authorization': 'Bearer ' + TOKEN,
            'Content-Type': 'application/json',
            ...(options.headers || {})
        }
    });
    return resp.json();
}

// Toast 通知
function showToast(msg, type = 'success') {
    // 查找或创建 toast 元素
    let t = document.getElementById('toast');
    if (!t) {
        t = document.createElement('div');
        t.id = 'toast';
        t.className = 'toast';
        document.body.appendChild(t);
    }
    t.textContent = msg;
    t.className = `toast ${type}`;
    t.style.display = 'block';
    setTimeout(() => t.style.display = 'none', 3000);
}

// HTML 转义
function esc(s) {
    return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
           .replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
```

### 常见请求组件

#### 搜索/筛选栏
```html
<div class="search-bar" style="display:flex;gap:var(--space-3);margin-bottom:var(--space-4);">
    <input type="text" id="search-input" placeholder="搜索..."
           style="flex:1;padding:8px 12px;border:1px solid var(--border-color);
                  border-radius:var(--radius-md);font-size:var(--font-size-sm);
                  background:var(--bg-input);color:var(--text-primary);">
    <select id="filter-select"
            style="padding:8px 12px;border:1px solid var(--border-color);
                   border-radius:var(--radius-md);font-size:var(--font-size-sm);
                   background:var(--bg-input);color:var(--text-primary);">
        <option value="">全部</option>
    </select>
    <button class="btn btn-primary btn-sm" onclick="doSearch()">搜索</button>
</div>
```

#### 空状态
```html
<div class="empty-state">暂无数据</div>
```

#### 加载状态
```html
<div class="empty-state">加载中...</div>
```

#### 分页器
```html
<div class="pagination" style="display:flex;align-items:center;justify-content:center;gap:var(--space-2);margin-top:var(--space-5);">
    <button class="btn btn-outline btn-sm" onclick="goPage(current-1)" disabled>上一页</button>
    <span style="font-size:var(--font-size-sm);color:var(--text-secondary);">第 1/10 页</span>
    <button class="btn btn-outline btn-sm" onclick="goPage(current+1)">下一页</button>
</div>
```

#### 面包屑导航
```html
<div class="breadcrumb" style="display:flex;align-items:center;gap:var(--space-2);font-size:var(--font-size-sm);color:var(--text-muted);margin-bottom:var(--space-4);">
    <a href="/" style="color:var(--color-primary);">首页</a>
    <span>/</span>
    <span>{{ bot.name }}</span>
    <span>/</span>
    <span style="color:var(--text-primary);">知识库</span>
</div>
```
