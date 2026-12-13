# ba/ 第三方素材与代码来源

本目录是 WebUI 管理面板的蔚蓝档案（Blue Archive）风格外壳：样式、贴图、图标、主标题标志生成器与点击光效引擎。
下面逐项记录每个第三方素材的上游仓库、许可证与版本；查不到的一律写「未记录」，不做推测。

> 版本号的唯一来源是本仓库根目录的 `README.md` / `CHANGELOG.md`（「素材与代码来源」一节），
> 素材目录内部没有随附版本文件或提交号，因此「提交」一栏全部未记录。

| 路径 | 内容 | 上游仓库 | 许可证 | 版本 / 提交 |
|---|---|---|---|---|
| `vendor/ba-click-fx/` | 点击光效引擎（ES 模块） | https://github.com/CialloKing/ba-click-fx | MIT，Copyright (c) 2026 CialloKing（`vendor/ba-click-fx/LICENSE`） | 仓库 README.md / CHANGELOG.md 记录为 1.3.9；目录内无版本文件，提交未记录 |
| `brand-logo/generator.js`、`brand-logo/halo.png`、`brand-logo/cross.png` | 主标题标志的 Canvas 绘制算法与两张贴图 | https://github.com/nulla2011/bluearchive-logo （`generator.js` 文件头注明改编自其 `src/canvas.ts` 与 `settings.ts`） | MIT，Copyright (c) 2023 nulla（`brand-logo/LICENSE.txt`） | 未记录 |
| `ba.css`、`ba-variants.css` | BA 风格组件样式 | https://github.com/Tommhy0/ba-frontend-style | MIT，Copyright (c) 2026 Tommhy0（`LICENSE`） | 仓库 README.md 记录为 v3.3.3；提交未记录 |
| `background/*.png`、`sprites/*.png`、`fx/*.png` | 场景背景、顶栏底纹、弹窗装饰等 UI 贴图 | 未记录 | 未记录 | 未记录 |
| `icons/bottom-nav-icons.svg`、`icons/navigation.svg`、`background/card-foot.svg` | 底部导航图标、设置页纹样、卡片角标 | 未记录 | 未记录 | 未记录 |
| `ba-effects-upstream.js` | 本项目自写的宿主适配器（挂载 / 输入 / 焦点 / 滚动 / 生命周期），不是第三方素材 | — | 随本仓库 | 文件头自述为 v3.1 host adapter |
| `LICENSE` | 本目录随附的许可文件（对应 ba-frontend-style 来源的样式） | — | MIT，Copyright (c) 2026 Tommhy0 | — |

## 补充说明

- `vendor/ba-click-fx/THIRD_PARTY_NOTICES.md`（上游自带）记录：其早期实现参考了 `DoomVoss/BASpark` 与
  `VanillaNahida/BA-Spark-Cursor`，两者均为 MIT，Copyright (c) 2026 Doom；上游已大幅重构，该文件仅保留署名。
- 贴图文件名（`Scenario_Bg`、`UITex_BGPoliLight_*`、`Common_Top_Menu_Bg`、`Common_Icon_*`、`Popup_Img_Deco_*`、
  `Image_AngleBtn_Deco`）与 `ba.css` 中「原始贴图 / 原始 NGUI 材质」的注释表明它们取自《蔚蓝档案》客户端 UI 资源；
  上游仓库与许可证未记录，版权归游戏权利方所有，本仓库仅随面板分发。
- 本目录不含任何字体文件：标题用系统字体现场绘制（`ba.css` 的 `@font-face` 只引用本机字体）。
- 运行时加载关系：`index.html` 加载 `ba-effects-upstream.js`（宿主适配器），适配器再动态 `import('./vendor/ba-click-fx/fx.js')`
  的原版引擎；`file://` 下不初始化，需要通过 HTTP 访问。
