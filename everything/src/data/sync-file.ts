/**
 * 云同步的纯逻辑：版本比较与提示文案。
 *
 * 这里刻意不放任何原生调用——文件上传、打开远端库、替换本机库都是原生能力，
 * 单测跑不了；把「怎么判断」和「怎么说」抽出来，才是能被测住的部分。
 */

/** 两侧库的版本关系 */
export type RevisionRelation = 'same' | 'remoteNewer' | 'localNewer'

export function compareRevision(local: number, remote: number): RevisionRelation {
  if (remote > local) return 'remoteNewer'
  if (remote < local) return 'localNewer'
  return 'same'
}

/** 覆盖前的提示文案。三种关系必须让用户看出「会不会丢东西」 */
export function describeRelation(relation: RevisionRelation, local: number, remote: number): string {
  switch (relation) {
    case 'remoteNewer':
      return `云端版本（第 ${remote} 次变更）比本机（第 ${local} 次）新，下载后本机的后续修改会被覆盖。`
    case 'localNewer':
      return `本机版本（第 ${local} 次变更）比云端（第 ${remote} 次）新，云端是旧数据，下载会用旧数据覆盖本机。`
    case 'same':
      return `云端与本机版本一致（都是第 ${local} 次变更），无需下载。`
  }
}

/** 两侧库的表结构版本关系。方向比大小更重要：只有「云端更高」是死路 */
export type SchemaRelation = 'same' | 'remoteNewer' | 'remoteOlder'

export function compareSchema(local: number, remote: number): SchemaRelation {
  if (remote > local) return 'remoteNewer'
  if (remote < local) return 'remoteOlder'
  return 'same'
}

/**
 * 云端库的表结构版本能不能被本机接受。
 *
 * 只拒绝「云端更高」这一侧：那份库里有本机建表语句表达不了的列，读下去会整体错位。
 * 云端更低则放行——换入后 `ensureSchema` 会按当前 DDL 把它升上来，
 * 拒绝它等于让用户为了一个不存在的「另一端新版本」白白升不了级、也下不了数据。
 */
export function isSchemaCompatible(localVersion: number, remoteVersion: number): boolean {
  return compareSchema(localVersion, remoteVersion) !== 'remoteNewer'
}

export function describeIncompatibleSchema(localVersion: number, remoteVersion: number): string {
  return `云端数据的表结构版本（${remoteVersion}）比本机（${localVersion}）新。这份数据由更新版本的 App 写入，本机读不了，请先把本机 App 升级到同一版本再下载。`
}

/**
 * 上传前要不要放行。
 *
 * 上传是整库覆盖：云端那份会被本机的库替换掉。若云端由更新版本的 App 写入，
 * 覆盖就等于把新版数据（以及新版才有的列）一起抹掉，而用户只会看到「上传成功」。
 * 所以宁可先中止，让他把本机 App 升上来再传。
 *
 * `remote === null` 表示云端还没有库，没有可覆盖的东西。
 */
export interface UploadGuard {
  allowed: boolean
  /** 中止时给用户看的说明；放行时为空串 */
  message: string
}

export function judgeUploadByRemoteSchema(
  localVersion: number,
  remoteVersion: number | null,
): UploadGuard {
  if (remoteVersion === null) return { allowed: true, message: '' }
  if (compareSchema(localVersion, remoteVersion) !== 'remoteNewer') {
    return { allowed: true, message: '' }
  }
  return {
    allowed: false,
    message: `已中止上传：云端库的表结构版本（${remoteVersion}）比本机（${localVersion}）新，说明云端由更新版本的 App 写入。继续上传会覆盖掉那份数据，请先把本机 App 升级到同一版本，或改用那台设备上传。`,
  }
}

/**
 * 下载前对表结构差异的提示；无需提示时返回 `null`。
 *
 * 只处理「云端更低」这一侧：这条也要让用户看见，否则他会以为是普通下载，
 * 不知道本机会顺手把云端那份旧结构的库升上来。不能在这里让他去升级 App——
 * 那是云端更高时才成立的动作。
 */
export function describeSchemaOnPull(localVersion: number, remoteVersion: number): string | null {
  if (compareSchema(localVersion, remoteVersion) === 'remoteOlder') {
    return `云端库的表结构版本（${remoteVersion}）比本机（${localVersion}）旧，下载后本机会把它升级到 ${localVersion}。`
  }
  return null
}

/**
 * 整库字节的校验和（32 位 FNV-1a，十六进制）。
 *
 * 上传后必须回读校验：WebDAV 服务端可能返回 2xx 却没真正落地，本项目踩过假成功的坑。
 * 只比长度不够——同长度但内容被截断/串了的情况存在。这里不做安全用途，
 * 只需要「两份字节是否一致」这个判断，FNV-1a 够快也够敏感。
 */
export function bytesChecksum(bytes: Uint8Array): string {
  let hash = 0x811c9dc5
  for (let i = 0; i < bytes.length; i += 1) {
    hash ^= bytes[i]
    // 乘 16777619，用移位避免超过 32 位浮点精度
    hash = (hash + ((hash << 1) + (hash << 4) + (hash << 7) + (hash << 8) + (hash << 24))) >>> 0
  }
  return hash.toString(16).padStart(8, '0')
}
