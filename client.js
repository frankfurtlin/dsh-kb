/**
 * dsh-kb —— client 半（浏览器）。
 *
 * 手写 ModuleLoader 工厂，不经打包：只依赖宿主已提供的 react，用 h() 直接构造元素。
 * 做两件事：
 *   1. 在侧栏常驻行（sidebar.panellist）注册一行「知识库」（order 3，紧随
 *      「插件」(0) 之后，位于「华尔街之狼」(5) 与「创作台」(6) 之前）。
 *   2. 在 main 座位注册 keyed 面板页：同源 iframe 指向宿主反代的 /kb/，
 *      工具条提供 返回对话 / 刷新 / 新窗口打开；报告正文也在 iframe 内打开。
 */
window.__ModuleLoader__.load({
  id: "dsh-kb",
  factory: function (require) {
    var module = { exports: {} };
    var exports = module.exports;
    Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });

    var react = require("react");
    var h = react.createElement;

    /** 侧栏行 id —— 同时是 main 座位的 key 与图标上的 data 锚点。 */
    var PANEL_ID = "kb";
    /** 侧栏顺序：插件 = 0，知识库 = 3，华尔街之狼 = 5，创作台 = 6，Automation tasks = 10，酒馆 = 12，紫微斗数 = 14。 */
    var PANEL_ORDER = 3;
    /** 宿主反代的地址（带尾斜杠，应用内部全用相对路径）。 */
    var APP_URL = "/kb/";

    var COLORS = {
      border: "color-mix(in srgb, currentColor 14%, transparent)",
      hairline: "color-mix(in srgb, currentColor 10%, transparent)",
      muted: "color-mix(in srgb, currentColor 58%, transparent)",
      chip: "color-mix(in srgb, currentColor 8%, transparent)",
    };
    var UI_FONT = "'Geist', 'Inter', 'Noto Sans CJK SC', 'Noto Sans SC', 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif";
    var UI_MONO = "'Geist Mono', 'SFMono-Regular', ui-monospace, 'Cascadia Mono', Menlo, monospace";

    /** 外壳工具条也走 veKnow 主题：字体从同一个 /kb/static 取，窄屏隐藏副标题。 */
    function ensureHostStyle() {
      if (typeof document === "undefined" || !document.head || document.getElementById("dsh-kb-host-style")) return;
      try {
        var style = document.createElement("style");
        style.id = "dsh-kb-host-style";
        style.textContent = [
          "@font-face{font-family:'Geist';src:url('" + APP_URL + "static/fonts/geist-400.ttf') format('truetype');font-weight:400;font-display:swap}",
          "@font-face{font-family:'Geist';src:url('" + APP_URL + "static/fonts/geist-500.ttf') format('truetype');font-weight:500;font-display:swap}",
          "@font-face{font-family:'Geist';src:url('" + APP_URL + "static/fonts/geist-600.ttf') format('truetype');font-weight:600;font-display:swap}",
          "[data-dsh-kb-panel] [data-dsh-kb-action]{transition:background .15s cubic-bezier(.23,1,.32,1),border-color .15s cubic-bezier(.23,1,.32,1)}",
          "[data-dsh-kb-panel] [data-dsh-kb-action]:hover{background:color-mix(in srgb, currentColor 6%, transparent) !important}",
          "@media (max-width:760px){[data-dsh-kb-panel] [data-dsh-kb-subtitle]{display:none}}",
          "@media (prefers-reduced-motion:reduce){[data-dsh-kb-panel] *{transition-duration:.001ms !important}}",
        ].join("\n");
        document.head.appendChild(style);
      } catch (error) {
        console.warn("[dsh-kb] host toolbar style skipped:", error && error.message ? error.message : error);
      }
    }

    /** 侧栏行图标：一本打开的书（和面板内的品牌标一致）。 */
    function KbPanelIcon(props) {
      var size = (props && props.size) || 16;
      return h(
        "svg",
        {
          "data-dsh-panel-entry": PANEL_ID,
          viewBox: "0 0 16 16",
          width: size,
          height: size,
          fill: "none",
          stroke: "currentColor",
          strokeWidth: "1.3",
          strokeLinecap: "round",
          strokeLinejoin: "round",
          preserveAspectRatio: "xMidYMid meet",
          "aria-hidden": "true",
        },
        // 左右两页在中缝相接（旧版两页各只有 4 单位宽，16px 下看着像被压扁）
        h("path", { d: "M2.6 3.2h4.1c.8 0 1.3.5 1.3 1.2v8.4c0-.6-.5-1-1.3-1H2.6z" }),
        h("path", { d: "M13.4 3.2H9.3c-.8 0-1.3.5-1.3 1.2v8.4c0-.6.5-1 1.3-1h4.1z" }),
      );
    }

    function ToolbarButton(props) {
      var disabled = !!props.disabled;
      return h(
        "button",
        {
          type: "button",
          onClick: props.onClick,
          disabled: disabled,
          title: props.title || "",
          "data-dsh-kb-action": props.action || "",
          style: {
            height: 28,
            padding: "0 10px",
            borderRadius: 6,
            border: "1px solid " + COLORS.border,
            background:
              props.primary && !disabled
                ? "color-mix(in srgb, currentColor 8%, transparent)"
                : "transparent",
            color: "inherit",
            font: "inherit",
            fontSize: 12,
            fontWeight: 500,
            lineHeight: 1,
            cursor: disabled ? "default" : "pointer",
            opacity: disabled ? 0.45 : 1,
            whiteSpace: "nowrap",
          },
        },
        props.children,
      );
    }

    /** 主面板页：工具条 + 同源 iframe。 */
    function KbPanelPage(props) {
      var injected = props || {};
      var frameRef = react.useRef(null);

      var reload = function () {
        var frame = frameRef.current;
        // 直接改 DOM src：只重载 iframe，不重挂整个面板组件。
        if (frame) frame.src = APP_URL + "?t=" + Date.now();
      };
      var backToConversation = function () {
        try {
          if (injected.selectConversation) injected.selectConversation();
        } catch (error) {
          console.warn("[dsh-kb] 返回对话失败:", error);
        }
      };

      return h(
        "div",
        {
          "data-dsh-kb-panel": "",
          style: { display: "flex", flexDirection: "column", height: "100%", minHeight: 0 },
        },
        h(
          "div",
          {
            "data-dsh-kb-toolbar": "",
            style: {
              display: "flex",
              alignItems: "center",
              gap: 10,
              height: 42,
              padding: "0 16px",
              borderBottom: "1px solid " + COLORS.hairline,
              background: "color-mix(in srgb, currentColor 2%, transparent)",
              fontFamily: UI_FONT,
              flexShrink: 0,
              boxSizing: "border-box",
            },
          },
          h(
            "span",
            {
              style: {
                fontSize: 13,
                fontWeight: 600,
                letterSpacing: "-0.02em",
                lineHeight: 1,
                whiteSpace: "nowrap",
              },
            },
            "知识库",
          ),
          h(
            "span",
            {
              "data-dsh-kb-subtitle": "",
              style: {
                fontSize: 9.5,
                fontFamily: UI_MONO,
                letterSpacing: "0.08em",
                textTransform: "uppercase",
                color: COLORS.muted,
                whiteSpace: "nowrap",
              },
            },
            "报告 · 搜索 · 分类浏览",
          ),
          h("span", { style: { flex: 1 } }),
          h(
            ToolbarButton,
            { action: "back", onClick: backToConversation, title: "回到对话" },
            "返回对话",
          ),
          h(ToolbarButton, { action: "reload", onClick: reload, title: "重新加载知识库" }, "刷新"),
          h(
            "a",
            {
              "data-dsh-kb-action": "open",
              href: APP_URL,
              target: "_blank",
              rel: "noreferrer",
              style: {
                display: "inline-flex",
                alignItems: "center",
                height: 28,
                padding: "0 8px",
                borderRadius: 6,
                color: COLORS.muted,
                fontFamily: UI_FONT,
                fontSize: 12,
                fontWeight: 500,
                textDecoration: "none",
                whiteSpace: "nowrap",
              },
            },
            "新窗口打开",
          ),
        ),
        h("iframe", {
          ref: frameRef,
          src: APP_URL,
          title: "知识库",
          "data-dsh-kb-frame": "",
          style: { flex: 1, minHeight: 0, width: "100%", border: 0, background: "transparent" },
        }),
      );
    }

    var inject = ["slots", "layout"];

    function apply(ctx) {
      ensureHostStyle();
      var disposers = [];

      var selectConversation = function () {
        try {
          ctx.layout.selectPanel(null);
        } catch (error) {
          console.warn("[dsh-kb] 返回对话失败:", error);
        }
      };

      try {
        var slots = ctx.slots;
        disposers.push(
          slots.inject("sidebar.panellist", function () {
            return slots.register(
              {
                name: "sidebar.panellist",
                id: PANEL_ID,
                order: PANEL_ORDER,
                label: function () {
                  return "知识库";
                },
              },
              KbPanelIcon,
            );
          }),
        );
        disposers.push(
          slots.inject("main", function () {
            return slots.register(
              {
                name: "main",
                key: PANEL_ID,
                inject: function () {
                  return { selectConversation: selectConversation };
                },
              },
              KbPanelPage,
            );
          }),
        );
      } catch (error) {
        console.warn("[dsh-kb] panel registration failed:", error);
      }

      ctx.effect(function () {
        return function () {
          for (var i = 0; i < disposers.length; i += 1) {
            try {
              disposers[i]();
            } catch {}
          }
          disposers.length = 0;
        };
      }, "dsh-kb: ui mounts");
    }

    exports.apply = apply;
    exports.inject = inject;
    return module.exports;
  },
});
