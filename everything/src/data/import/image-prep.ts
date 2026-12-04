import { File } from 'expo-file-system'
import { ImageManipulator, SaveFormat } from 'expo-image-manipulator'
import type { ImageRef } from 'expo-image-manipulator'

import { MAX_LONG_EDGE, resizeTarget } from './image-size'
import type { PixelSize } from './image-size'

/**
 * 识别前的图片预处理：把相册里的大图压到识别用得着的尺寸，并算出内容哈希。
 *
 * 只做两件事——压缩与哈希。不做裁剪、不做深色反转换（是否反转由 POC 数据决定，见 spec「引擎与前置」）。
 * 压缩产物落在应用缓存目录，用完由调用方 `dispose()` 删掉：原图始终留在相册，应用内不留副本。
 */

/** 压缩质量：0.9 对文字截图足够，再低会在小字号费用列上糊掉 */
const COMPRESS_QUALITY = 0.9

/** 一张待识别图片：相册给的临时 uri 与原始像素尺寸 */
export interface SourceImage extends PixelSize {
  uri: string
}

export interface PreparedImage extends PixelSize {
  uri: string
  /** 内容哈希（SHA-256，十六进制），写进交易流水的溯源信息；取不到时为 '' */
  imageHash: string
  /** 删掉压缩产生的临时文件；没有压缩时什么都不做 */
  dispose: () => void
}

/**
 * 内容哈希：SHA-256 十六进制，同机重复导入同一张图得到同一个值。
 *
 * 哈希只写进溯源信息、不参与判重，读不到不该让整张图报废——相册偶尔给出应用
 * 读不了的 URI（content:// 权限、临时文件已被清理），这里退化成空串继续识别。
 */
async function digestOf(uri: string): Promise<string> {
  try {
    return await new File(uri).digest('SHA-256')
  } catch {
    return ''
  }
}

/** 压缩（需要时）并计算内容哈希；调用方负责调用 `dispose()` 清理临时文件 */
export async function prepareImage(source: SourceImage): Promise<PreparedImage> {
  const target = resizeTarget(source)
  // 相册偶尔不给宽高（0 或负数）：这时也要走一遍降采样，顺便把真实尺寸读出来给解析层用
  const unknownSize = !(source.width > 0) || !(source.height > 0)
  if (!target && !unknownSize) {
    return {
      uri: source.uri,
      width: source.width,
      height: source.height,
      imageHash: await digestOf(source.uri),
      dispose: () => {},
    }
  }

  // 解码阶段就按目标尺寸降采样：整张原图不进内存，30 张连选也不会被 OOM 拖死
  const context = ImageManipulator.manipulate(source.uri, {
    maxWidth: target?.width ?? MAX_LONG_EDGE,
    maxHeight: target?.height ?? MAX_LONG_EDGE,
  })
  if (target) context.resize({ width: target.width, height: target.height })

  // 渲染结果与上下文都是原生共享对象：用完不 release 会一直占着位图内存，
  // 连选几十张时正是靠这里把峰值压下去的
  let rendered: ImageRef | null = null
  try {
    rendered = await context.renderAsync()
    const saved = await rendered.saveAsync({ compress: COMPRESS_QUALITY, format: SaveFormat.JPEG })

    // 落盘失败（缓存目录不可写、图片解码出 0 字节）要让上层退回原图，而不是拿一个空文件去识别
    const file = new File(saved.uri)
    if (!file.exists || file.size === 0) throw new Error('压缩后的图片写入失败')

    return {
      uri: saved.uri,
      width: saved.width,
      height: saved.height,
      imageHash: await digestOf(saved.uri),
      dispose: () => {
        const temp = new File(saved.uri)
        if (temp.exists) temp.delete()
      },
    }
  } finally {
    rendered?.release()
    context.release()
  }
}
