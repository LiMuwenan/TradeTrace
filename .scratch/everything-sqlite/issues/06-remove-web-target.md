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

**Status:** done（2026-12-01）

- [x] 构建脚本里的 Web 相关脚本删除，Web 运行时依赖（`react-dom`、`react-native-web`）不再直接声明
- [x] 应用配置里的 `web` 段删除（输出模式、favicon）
- [x] 项目规则文件更新：说明改为仅 Android；交付验证标准删掉 Web 构建与浏览器实测两条，并把 Android bundle 构建提为必过项
- [x] `README` 更新：删掉双端表述、`web` / `export:web` 命令、Web CORS 说明
- [x] 执行 `npm run web` 得到 `Missing script: "web"` 而非静默失败
- [x] 依赖重装后 `expo export -p android` 构建成功
- [x] `typecheck` 与全部用例在移除依赖后仍通过
- [x] 工作区不留旧的 Web 构建产物

## 备注

**执行结果**

- `typecheck`：0 error。
- `test`：17 个文件 / 113 用例全通过，与改造前基线完全一致。
- `expo export -p android`：成功，产出 1 个 hbc bundle（2.7 MB）+ 26 个 assets。
- `npm run web`：`npm error Missing script: "web"`。

**与票面不符、需要记录的三点**

1. **`react-dom` / `react-native-web` 只是不再「直接声明」，无法真正从依赖树移除。** 它们是 `expo`、`expo-router`、`expo-system-ui` 的传递依赖，`node_modules` 里仍然存在。这是 SDK 58 的既成事实，不是本票没做到。
2. **`expo install --check` 仍报告 6 个包版本落后**（`expo-splash-screen`、`expo-status-bar`、`expo-system-ui`、`react-native` 0.88.0→0.88.1、`react-native-safe-area-context`、`react-native-screens`）。已核对 `HEAD` 版本的 `package.json`，这些版本号在本次改动前就是如此，属既有漂移，与本票无关；也没有顺手升级——那会让这次提交的意图变模糊，应单独处理。
3. **README 的「本地存储 / 同步」描述没有改成 SQLite**。本票已排到 01 之前执行，此时存储仍是 AsyncStorage、同步仍在传 JSON，写成 SQLite 等于让文档描述一个还不存在的状态。这项已移到 07（整体验证）执行。

**顺带清理**：`ui.tsx` 里 4 处 `Platform.OS === 'web'` 的三元分支改为 Android 分支的字面值（`flex-end`、`88%`、`0`），行为不变，去掉死代码。
