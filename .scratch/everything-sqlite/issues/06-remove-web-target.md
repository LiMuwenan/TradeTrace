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

**Status:** ready-for-agent

- [ ] 构建脚本里的 Web 相关脚本删除，Web 运行时依赖（`react-dom`、`react-native-web`）从依赖中移除
- [ ] 应用配置里的 `web` 段删除（输出模式、favicon）
- [ ] 项目规则文件更新：说明改为仅 Android；交付验证标准删掉 Web 构建与浏览器实测两条，并把 Android bundle 构建提为必过项
- [ ] `README` 更新：删掉双端表述与 `web` 命令，本地存储说明改为 SQLite，同步说明改为传库文件
- [ ] 执行 `npm run web` 得到「未知脚本」而非静默失败
- [ ] 依赖重装后 `expo install --check` 版本匹配、`expo export -p android` 构建成功
- [ ] `typecheck` 与全部用例在移除依赖后仍通过
- [ ] 工作区不留旧的 Web 构建产物
