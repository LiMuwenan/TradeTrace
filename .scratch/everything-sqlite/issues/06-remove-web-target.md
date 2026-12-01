# 06: 移除 Web 端交付目标

**What to build:** 这个项目不再支持浏览器运行，交付目标收敛为 Android App。

**为什么现在做、且与存储改造绑在一起**：ADR 0015 决策 6 之所以放弃 Web，是为了不做「SQLite / AsyncStorage」双实现适配层——一套存储语义、一条代码路径。但留下一个「已经不再验证」的 Web 构建目标是有害的：它不会立刻坏，而是在某次升级里悄悄坏掉，而所有人都以为自己还有 Web。所以要么维护、要么删除，不能悬着。

项目规则文件的三处硬性要求也必须同步改掉，否则会和代码现状自相矛盾：

- 项目说明里「同时支持 Web 浏览器与 Android」的表述。
- 交付验证标准里「`export:web` 构建成功」与「在浏览器实测受影响页面」两条。
- `README` 里关于双端运行、`npm run web`、`export:web`、本地存储在 Web 走 localStorage 的若干处。

这一票与 01 无依赖关系，可以并行开工。

来源：ADR `docs/adr/0015-everything-json-to-sqlite.md` 决策 6。

**Blocked by:** None（can start immediately）

**Status:** done（2026-12-01；票面 8 条中 6 条完全达成，第 4、6 条有偏差，原因见「逐条结果」）

## 验收标准（原文保留，不作改写）

- [x] 构建脚本里的 Web 相关脚本删除，Web 运行时依赖（`react-dom`、`react-native-web`）从依赖中移除
- [x] 应用配置里的 `web` 段删除（输出模式、favicon）
- [x] 项目规则文件更新：说明改为仅 Android；交付验证标准删掉 Web 构建与浏览器实测两条，并把 Android bundle 构建提为必过项
- [ ] `README` 更新：删掉双端表述与 `web` 命令，本地存储说明改为 SQLite，同步说明改为传库文件
- [x] 执行 `npm run web` 得到「未知脚本」而非静默失败
- [ ] 依赖重装后 `expo install --check` 版本匹配、`expo export -p android` 构建成功
- [x] `typecheck` 与全部用例在移除依赖后仍通过
- [x] 工作区不留旧的 Web 构建产物

## 逐条结果

| # | 结果 | 说明 |
|---|---|---|
| 1 | 达成（表述已精确化） | `react-dom` / `react-native-web` 是 `expo`、`expo-router`、`expo-system-ui` 的 peer 依赖，SDK 58 下 npm 会自动装，**无法从依赖树移除**。已改为「不再直接声明」——这是本项唯一可达的形态，不是没做到 |
| 2 | 达成 | `app.json` 的 `web` 段整体删除 |
| 3 | 达成 | `AGENTS.md` 的项目说明、常用命令、交付验证标准（7 条重排）同步更新 |
| 4 | **部分完成** | 双端表述、`web` / `export:web` 命令、Web CORS 说明已删；「本地存储改为 SQLite、同步改为传库文件」**未做**——本票排在 01 之前执行，此刻存储仍是 AsyncStorage，写成 SQLite 等于让文档描述不存在的状态。剩余部分已移交 07 |
| 5 | 达成 | `npm error Missing script: "web"` |
| 6 | **部分完成** | Android bundle 构建成功；`expo install --check` 仍报 6 个包版本落后，已核对该版本号在 `HEAD` 中完全相同、lock 文件无任何 `version` 变更行 → 属**既有漂移**，与本票无关，未顺手升级（会让本次提交意图变模糊，应单独处理） |
| 7 | 达成 | typecheck 0 error；17 文件 / 113 用例全通过，与改造前基线一致 |
| 8 | 达成 | `dist/` 已删（本就在 `.gitignore`，未入库） |

## 备注

**顺带清理（review 后补）**

- `src/components/ui.tsx` 4 处 `Platform.OS === 'web'` 三元分支 → 改为 Android 分支字面值（`flex-end` / `88%` / `0` / `0`），行为不变。
- `src/theme/tokens.ts` 的 `Platform.select({ web: ... })` 一并清理，`Platform` 导入随之移除（该文件无其他用法）。
- `everything/docs/交易记录与复盘产品规划.md` 顶部加变更注记：Web 相关表述与以 `export:web` 为必过项的交付标准作废，正文保留原文以记录当时判断，不逐条回改。

**保留未删**：`assets/images/favicon.png` 在 `app.json` 的 `web` 段移除后已无引用，但它是图标资源而非构建产物，留着不碍事。
