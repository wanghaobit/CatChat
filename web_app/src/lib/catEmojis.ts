export const CatEmojiPack = {
  CATGIRL: 'CATGIRL',
  CREAM: 'CREAM',
  ORANGE: 'ORANGE',
  INK: 'INK',
} as const

export type CatEmojiPack = (typeof CatEmojiPack)[keyof typeof CatEmojiPack]

export interface CatEmojiItem {
  code: string
  pack: CatEmojiPack
  file: string
  label: string
}

export const CAT_EMOJI_PACKS: readonly CatEmojiPack[] = ['CATGIRL', 'CREAM', 'ORANGE', 'INK']

export const ALL_CAT_EMOJIS: readonly CatEmojiItem[] = [
  { code: '[猫娘撒娇]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_01_cute.webp', label: '猫娘撒娇' },
  { code: '[猫娘开心]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_02_smile.webp', label: '猫娘开心' },
  { code: '[猫娘星星眼]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_03_star.webp', label: '猫娘星星眼' },
  { code: '[猫娘心动]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_04_love.webp', label: '猫娘心动' },
  { code: '[猫娘笑哭]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_05_laughcry.webp', label: '猫娘笑哭' },
  { code: '[猫娘得意]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_06_smug.webp', label: '猫娘得意' },
  { code: '[猫娘害羞]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_07_shy.webp', label: '猫娘害羞' },
  { code: '[猫娘调皮]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_08_wink.webp', label: '猫娘调皮' },
  { code: '[猫娘贴贴]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_09_snuggle.webp', label: '猫娘贴贴' },
  { code: '[猫娘点赞]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_10_thumbsup.webp', label: '猫娘点赞' },
  { code: '[猫娘委屈]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_11_teary.webp', label: '猫娘委屈' },
  { code: '[猫娘大哭]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_12_cry.webp', label: '猫娘大哭' },
  { code: '[猫娘生气]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_13_angry.webp', label: '猫娘生气' },
  { code: '[猫娘震惊]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_14_shock.webp', label: '猫娘震惊' },
  { code: '[猫娘流汗]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_15_sweat.webp', label: '猫娘流汗' },
  { code: '[猫娘疑惑]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_16_confused.webp', label: '猫娘疑惑' },
  { code: '[猫娘晕了]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_17_dizzy.webp', label: '猫娘晕了' },
  { code: '[猫娘困了]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_18_sleepy.webp', label: '猫娘困了' },
  { code: '[猫娘酷]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_19_cool.webp', label: '猫娘酷' },
  { code: '[猫娘馋了]', pack: 'CATGIRL', file: '/cat-emojis/cat_emoji_gm_20_drool.webp', label: '猫娘馋了' },
  { code: '[白猫开心]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_01_happy.webp', label: '白猫开心' },
  { code: '[白猫得意]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_02_smug.webp', label: '白猫得意' },
  { code: '[白猫心动]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_03_love.webp', label: '白猫心动' },
  { code: '[白猫惊喜]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_04_star.webp', label: '白猫惊喜' },
  { code: '[白猫无语]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_05_blank.webp', label: '白猫无语' },
  { code: '[白猫委屈]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_06_cry.webp', label: '白猫委屈' },
  { code: '[白猫困了]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_07_sleep.webp', label: '白猫困了' },
  { code: '[白猫疑惑]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_08_confused.webp', label: '白猫疑惑' },
  { code: '[白猫点赞]', pack: 'CREAM', file: '/cat-emojis/cat_emoji_cr_09_thumbsup.webp', label: '白猫点赞' },
  { code: '[橘猫开心]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_01_happy.webp', label: '橘猫开心' },
  { code: '[橘猫得意]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_02_smug.webp', label: '橘猫得意' },
  { code: '[橘猫抱心]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_03_heart.webp', label: '橘猫抱心' },
  { code: '[橘猫惊讶]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_04_shock.webp', label: '橘猫惊讶' },
  { code: '[橘猫流汗]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_05_sweat.webp', label: '橘猫流汗' },
  { code: '[橘猫委屈]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_06_cry.webp', label: '橘猫委屈' },
  { code: '[橘猫睡觉]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_07_sleep.webp', label: '橘猫睡觉' },
  { code: '[橘猫疑惑]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_08_confused.webp', label: '橘猫疑惑' },
  { code: '[橘猫点赞]', pack: 'ORANGE', file: '/cat-emojis/cat_emoji_or_09_thumbsup.webp', label: '橘猫点赞' },
  { code: '[线猫开心]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_01_happy.webp', label: '线猫开心' },
  { code: '[线猫得意]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_02_smug.webp', label: '线猫得意' },
  { code: '[线猫心动]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_03_love.webp', label: '线猫心动' },
  { code: '[线猫惊讶]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_04_shock.webp', label: '线猫惊讶' },
  { code: '[线猫无语]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_05_blank.webp', label: '线猫无语' },
  { code: '[线猫委屈]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_06_cry.webp', label: '线猫委屈' },
  { code: '[线猫闭眼]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_07_sleep.webp', label: '线猫闭眼' },
  { code: '[线猫疑惑]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_08_confused.webp', label: '线猫疑惑' },
  { code: '[线猫招手]', pack: 'INK', file: '/cat-emojis/cat_emoji_ink_09_wave.webp', label: '线猫招手' },
]

export const CAT_EMOJI_ITEMS = ALL_CAT_EMOJIS
export const CAT_EMOJI_LIST = ALL_CAT_EMOJIS
export type CatEmoji = CatEmojiItem

export const CAT_EMOJI_BY_CODE: Readonly<Record<string, CatEmojiItem>> =
  Object.fromEntries(ALL_CAT_EMOJIS.map((item) => [item.code, item]))

export const CAT_EMOJI_REGISTRY = CAT_EMOJI_BY_CODE
export const CAT_EMOJI_MAP = CAT_EMOJI_BY_CODE

export const CATGIRL_EMOJI_CODES: readonly string[] = ALL_CAT_EMOJIS
  .filter((item) => item.pack === 'CATGIRL')
  .map((item) => item.code)

export function catEmojisForPack(pack: CatEmojiPack): CatEmojiItem[] {
  return ALL_CAT_EMOJIS.filter((item) => item.pack === pack)
}

export type CatEmojiSegment =
  | { type: 'text'; text: string }
  | { type: 'emoji'; item: CatEmojiItem }

export function parseCatEmojiSegments(text: string): CatEmojiSegment[] {
  if (!text) return []
  const segments: CatEmojiSegment[] = []
  let buffer = ''
  let index = 0
  const flush = () => {
    if (buffer) {
      segments.push({ type: 'text', text: buffer })
      buffer = ''
    }
  }
  while (index < text.length) {
    if (text[index] === '[') {
      const close = text.indexOf(']', index + 1)
      if (close > index) {
        const candidate = text.slice(index, close + 1)
        const item = CAT_EMOJI_BY_CODE[candidate]
        if (item) {
          flush()
          segments.push({ type: 'emoji', item })
          index = close + 1
          continue
        }
      }
    }
    buffer += text[index]
    index += 1
  }
  flush()
  return segments
}

export function extractStandaloneCatEmojis(text: string): CatEmojiItem[] | null {
  const compact = Array.from(text).filter((ch) => !/\s/.test(ch)).join('')
  if (!compact) return null
  const items: CatEmojiItem[] = []
  let index = 0
  while (index < compact.length) {
    if (compact[index] !== '[') return null
    const close = compact.indexOf(']', index + 1)
    if (close < 0) return null
    const item = CAT_EMOJI_BY_CODE[compact.slice(index, close + 1)]
    if (!item) return null
    items.push(item)
    if (items.length > 3) return null
    index = close + 1
  }
  return items.length >= 1 && items.length <= 3 ? items : null
}

const CAT_EMOJI_CODES_LONGEST_FIRST = Object.keys(CAT_EMOJI_BY_CODE)
  .sort((a, b) => b.length - a.length)

export function deleteLastCatEmojiOrChar(text: string): string {
  if (!text) return text
  for (const code of CAT_EMOJI_CODES_LONGEST_FIRST) {
    if (text.endsWith(code)) {
      return text.slice(0, -code.length)
    }
  }
  const chars = Array.from(text)
  chars.pop()
  return chars.join('')
}

export function appendCatEmojiCode(text: string, code: string): string {
  return `${text}${code}`
}
