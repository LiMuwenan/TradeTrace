---
id: 08
title: 真机上 OCR 报原生异常（模拟器正常）
status: in-progress
blocked_by: [04]
---

# 08: 真机上 OCR 报原生异常（模拟器正常）

**现象：** 同一个包，模拟器上逐张识别正常；真机上每张图都失败，报
`Exception in hostfunction: … on a null object reference`
（产品流程里已被 `ocrErrorMessage` 翻成「读取这张图时原生模块报错，换一张图或重开应用再试」）。

**已排除：**

- 不是图片太大／压缩问题：`image-prep` 的压缩产物与原图**都**失败，走的是不同文件、不同尺寸。
- 不是相册 URI 形态问题：`expo-image-picker` 的 Android 实现（`RawImageExporter` / `MediaHandler`）会把选中的图复制到 cache，返回 `file://`，ML Kit 拿到的一直是本地文件路径。
- 不是链接问题：`NativeModules.TextRecognition` 存在（否则会走 `LINKING_ERROR` 分支，文案完全不同）。
- 已加兜底仍失败：预处理失败退回原图、压缩图失败重试原图，两条路都试过才报错（见 05 号修复记录）。

**待确认（诊断屏 `设置 → OCR 诊断（内部）`）：**

- [x] 真机装的是调试包还是发布包 → **发布包（无 Metro）**
- [x] 失败发生在「压缩」还是「识别」这一步 → 压缩成功（900×2000），三条识别调用全失败
- [x] 原生异常原文 → `Exception in HostFunction: Attempt to invoke virtual method 'java.lang.Class java.lang.Object.getClass()' on a null object reference`（无 Java 栈）
- [x] 拉丁模型对照 → **拉丁也失败**，说明不是中文模型，而是 ML Kit 组件整体没注册上

**结论（2026-12-04）：** 发布包开了 R8（`android.enableMinifyInReleaseBuilds=true`），ML Kit 的 registrar 靠
manifest 字符串 + 反射加载，被裁掉后 `getClient()` 拿到空注册表 → 原生层空指针。
修复：`plugins/with-android-proguard.js` 关掉 release 混淆并补 ML Kit keep 规则，`app.json` 登记。
待真机用重新 prebuild + assembleRelease 的包复测；若仍失败，改用 debug 包在同一台手机对照。

**方向（原计划，供参考）：**


1. 引擎初始化问题 → 检查设备侧 ML Kit 依赖（`com.google.mlkit:text-recognition-chinese:16.0.1`），
   已知同类案例是某些机型 `Failed to init thin text recognizer`，需要更新/重置设备上的 Google Play 服务后复测。
2. 只剩中文模型坏 → 考虑换引擎或改依赖形态（Play Services 版 / 自建 OCR），改动大，先有结论再动手。

**验收：** 真机上导入 3 张同花顺截图，能识别出待确认笔且无原生异常；模拟器行为不回退。
