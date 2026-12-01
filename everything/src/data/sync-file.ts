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

/**
 * 云端库的表结构版本必须与本机一致。
 *
 * 不做向前兼容：跨版本的列差异会让读取直接错位，宁可报错让用户升级 App，
 * 也不要读出一份半对的数据。
 */
export function isSchemaCompatible(localVersion: number, remoteVersion: number): boolean {
  return localVersion === remoteVersion
}

export function describeIncompatibleSchema(localVersion: number, remoteVersion: number): string {
  return `云端数据的表结构版本（${remoteVersion}）与本机（${localVersion}）不一致，请先把两端 App 升级到同一版本。`
}
