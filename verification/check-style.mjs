#!/usr/bin/env node
/**
 * dsh-kb 视觉规范闸门：全站文字禁止下划线。
 * 规则见 docs/DESIGN.md「文字与链接（强制）」。
 *
 * 扫描插件自己的页面样式与内联 CSS，禁止：
 *  - text-decoration / text-decoration-line 含 underline
 *  - text-underline-offset
 *  - 任何 :hover / :focus / :active / :visited 规则用 border-bottom 画线
 *  - 带 a 选择器的规则用 border-bottom 画线
 *  - 模板与脚本里的 <u> 标签
 *
 * 只做静态兜底；浏览器真实 hover 断言在 verification/verify-app.mjs 的 P15。
 * 用法：node verification/check-style.mjs（npm run check 已包含）
 */

import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, extname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const TARGETS = [
  'server/app/web/static',
  'server/app/web/templates',
  'server/app/api/routes',
  'server/app/services',
  'lib',
  'client.js',
]
const EXTENSIONS = new Set(['.css', '.html', '.js', '.py'])
const violations = []

function lineOf(text, index) {
  return text.slice(0, Math.max(0, index)).split('\n').length
}

function report(file, text, index, message) {
  violations.push(`${relative(ROOT, file)}:${lineOf(text, index)} ${message}`)
}

function walk(entry, out) {
  const full = resolve(ROOT, entry)
  let info
  try {
    info = statSync(full)
  } catch {
    return
  }
  if (info.isDirectory()) {
    for (const name of readdirSync(full)) {
      if (name === 'node_modules' || name === '__pycache__' || name === 'media' || name === 'fonts') continue
      walk(join(entry, name), out)
    }
    return
  }
  if (EXTENSIONS.has(extname(full))) out.push(full)
}

function blankComments(text, ext) {
  let out = text
    .replace(/\/\*[\s\S]*?\*\//g, (block) => block.replace(/[^\n]/g, ' '))
    .replace(/<!--[\s\S]*?-->/g, (block) => block.replace(/[^\n]/g, ' '))
  if (ext === '.py' || ext === '.js') {
    out = out
      .split('\n')
      .map((line) => (/^\s*(\/\/|#)/.test(line) ? ' '.repeat(line.length) : line))
      .join('\n')
  }
  return out
}

const TEXT_UNDERLINE = /\btext-decoration(?:-line)?\s*:\s*[^;{}\n]*\bunderline\b/gi
const UNDERLINE_OFFSET = /\btext-underline-offset\s*:/gi
const UNDERLINE_TAG = /<u(?:\s|>)/gi
const ANCHOR_SELECTOR = /(^|[\s>+~,(])a(?=$|[\s.:#\[>+~,)])/i
const PSEUDO_STATE = /:(?:hover|focus|focus-visible|active|visited)\b/i

function drawsBottomBorder(declarations) {
  const matches = declarations.matchAll(/\bborder-bottom(?:-(?:width|style|color))?\s*:\s*([^;}]+)/gi)
  for (const match of matches) {
    const prop = match[0].split(':')[0].toLowerCase()
    const value = match[1].trim().toLowerCase()
    if (prop.endsWith('-color')) continue
    if (/^(?:0(?:px|em|rem|%)?|none)\b/.test(value)) continue
    return true
  }
  return false
}

for (const target of TARGETS) {
  const files = []
  walk(target, files)
  for (const file of files) {
    const ext = extname(file)
    const raw = readFileSync(file, 'utf8')
    let text = blankComments(raw, ext)

    for (const [re, label] of [
      [TEXT_UNDERLINE, '禁止文字下划线（text-decoration: underline）'],
      [UNDERLINE_OFFSET, '禁止 text-underline-offset'],
      [UNDERLINE_TAG, '禁止 <u> 下划线标签'],
    ]) {
      re.lastIndex = 0
      let match
      while ((match = re.exec(text))) report(file, text, match.index, label)
    }

    // Python 的 f-string 里 CSS 花括号写作 {{ }}，归一化后再按规则块解析
    if (ext === '.py') text = text.replace(/\{\{/g, '{').replace(/\}\}/g, '}')
    const ruleRe = /([^{}]+)\{([^{}]*)\}/g
    let rule
    while ((rule = ruleRe.exec(text))) {
      const selector = rule[1].replace(/\s+/g, ' ').trim()
      if (!selector || selector.startsWith('@')) continue
      const declarations = rule[2]
      if (!/border-bottom/i.test(declarations)) continue
      const pseudo = PSEUDO_STATE.test(selector)
      const anchor = ANCHOR_SELECTOR.test(selector)
      if (pseudo) {
        report(file, text, rule.index, `禁止在交互态用 border-bottom 画下划线：${selector.slice(0, 90)}`)
      } else if (anchor && drawsBottomBorder(declarations)) {
        report(file, text, rule.index, `禁止给链接加 border-bottom 下划线：${selector.slice(0, 90)}`)
      }
    }
  }
}

if (violations.length) {
  console.error(`FAIL 文字下划线规范（${violations.length} 处）：`)
  for (const item of violations) console.error('  ' + item)
  process.exit(1)
}

console.log('PASS 文字下划线规范：未发现视觉下划线写法')
