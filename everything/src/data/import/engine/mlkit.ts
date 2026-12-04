import TextRecognition, { TextRecognitionScript } from '@react-native-ml-kit/text-recognition'

import type { OcrEngine, OcrLine } from '../types'
import { toOcrLines } from './mlkit-mapping'
import type { MlKitResult } from './mlkit-mapping'

/** 转出去给内部诊断屏用，避免第二个文件直接 import 原生包 */
export { TextRecognitionScript }

/**
 * Android 识别引擎：ML Kit 中文文本识别。
 *
 * 用的是内置模型（`text-recognition-chinese`），不依赖 GMS 在线下载，
 * 也不上传图片。整个仓库只有这一个文件 import ML Kit，
 * 解析层、计划层与页面都只认 `OcrEngine` 接口。
 *
 * `script` 只为内部诊断屏留的：中文模型在真机上报原生异常时，用同一个引擎跑一次
 * 拉丁模型，能区分「中文模型没加载起来」还是「整个引擎/初始化坏了」。
 * 产品流程一律用默认的中文模型。
 */
export function createMlKitEngine(
  script: TextRecognitionScript = TextRecognitionScript.CHINESE,
): OcrEngine {
  return {
    async recognize(imageUri: string): Promise<OcrLine[]> {
      const result = (await TextRecognition.recognize(imageUri, script)) as MlKitResult
      return toOcrLines(result)
    },
  }
}
