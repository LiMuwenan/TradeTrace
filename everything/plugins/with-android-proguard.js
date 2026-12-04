const fs = require('fs')
const path = require('path')

const { withDangerousMod, withGradleProperties } = require('expo/config-plugins')

/**
 * release 包的安全配置：关掉 R8 混淆，并给 ML Kit 补 keep 规则。
 *
 * 起因：真机上（发布包）OCR 每次都抛
 * `Exception in HostFunction: Attempt to invoke virtual method
 *  'java.lang.Class java.lang.Object.getClass()' on a null object reference`，
 * 而模拟器（debug 包，不混淆）一切正常。压缩能跑、中文与拉丁模型报同一个错，
 * 说明问题不在图片也不在某个模型，而是 ML Kit 的识别组件根本没注册上。
 *
 * ML Kit 的组件注册是「manifest 里写类名字符串 + 运行时反射 Class.forName」，
 * R8 看不到字符串引用，会把那些 registrar 类改名或删掉，于是 getClient() 拿到
 * 空注册表，识别时在原生层空指针。
 *
 * 两条措施：
 * 1. `android.enableMinifyInReleaseBuilds=false` —— 自用应用，混淆收益远小于风险，
 *    直接关掉，保证 release 与 debug 行为一致；
 * 2. 仍然写一份 ML Kit 的 keep 规则 —— 将来若为了体积重新开启混淆，规则已就位。
 *
 * 这两处都只能改生成出来的原生工程，所以放在 config plugin 里，由 prebuild 每次写入
 * （android/ 不入库，手改会被下次 prebuild 冲掉）。
 *
 * 见 .scratch/trade-import/issues/08-ocr-real-device-failure.md
 */

const MINIFY_KEY = 'android.enableMinifyInReleaseBuilds'

const MLKIT_KEEP_RULES = `
# --- ML Kit（由 plugins/with-android-proguard.js 写入）---
# 识别组件靠 manifest 中的类名字符串 + 反射注册，混淆会把它们裁掉或改名，
# 表现为识别时原生层报 "Attempt to invoke virtual method ... on a null object reference"。
-keep class com.google.mlkit.** { *; }
-keep class com.google.android.gms.internal.mlkit_vision_text** { *; }
-keep class com.google.android.gms.internal.mlkit_vision_common** { *; }
-keep class com.google.android.gms.internal.mlkit_common** { *; }
-dontwarn com.google.mlkit.**
`

module.exports = function withAndroidProguard(config) {
  const withProps = withGradleProperties(config, (cfg) => {
    const items = cfg.modResults
    const existing = items.find(
      (item) => item.type === 'property' && item.key === MINIFY_KEY,
    )
    if (existing) {
      existing.value = 'false'
    } else {
      items.push({ type: 'property', key: MINIFY_KEY, value: 'false' })
    }
    return cfg
  })

  return withDangerousMod(withProps, [
    'android',
    async (cfg) => {
      const file = path.join(cfg.modRequest.platformProjectRoot, 'app', 'proguard-rules.pro')
      const current = fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : ''
      if (!current.includes('com.google.mlkit')) {
        fs.writeFileSync(file, `${current.trimEnd()}\n${MLKIT_KEEP_RULES}`, 'utf8')
      }
      return cfg
    },
  ])
}
