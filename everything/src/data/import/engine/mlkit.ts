import TextRecognition, { TextRecognitionScript } from '@react-native-ml-kit/text-recognition'

import type { OcrEngine, OcrLine } from '../types'
import { toOcrLines } from './mlkit-mapping'
import type { MlKitResult } from './mlkit-mapping'

/**
 * Android 识别引擎：ML Kit 中文文本识别。
 *
 * 用的是内置模型（`text-recognition-chinese`），不依赖 GMS 在线下载，
 * 也不上传图片。整个仓库只有这一个文件 import ML Kit，
 * 解析层、计划层与页面都只认 `OcrEngine` 接口。
 */
export function createMlKitEngine(): OcrEngine {
  return {
    async recognize(imageUri: string): Promise<OcrLine[]> {
      const result = (await TextRecognition.recognize(
        imageUri,
        TextRecognitionScript.CHINESE,
      )) as MlKitResult
      return toOcrLines(result)
    },
  }
}
