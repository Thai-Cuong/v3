export const SHOPEE_CAPTION_MAX_LEN = 150

export const DEFAULT_CAPTION_TEMPLATE = '{product_name} — xem ngay giỏ hàng góc trái {hashtags}'
export const DEFAULT_HASHTAGS = '#shopeevideo #review #sanphamhay'

const DECORATIVE_RE =
  /[\uFFFC\u200B-\u200F\uFE0E\uFE0F\u2060\u2600-\u27BF\u{1F300}-\u{1FAFF}❈★☆✦✧❤♡♥♦♣♠♪♫🔥💥⚡✨✅✔⭐👉👇🛒🎁💯]+/gu
const BRACKET_BLOCK_RE = /\[[^\]]*\]|【[^】]*】|「[^」]*」|『[^』]*』|《[^》]*》|\([^)]*\)/g
const UNCLOSED_BRACKET_RE = /(?:\[[^\]]*|【[^】]*|\([^)]*)$/
const STRAY_BRACKETS_RE = /[\[\]【】「」『』《》()]/g
const URL_RE = /https?:\/\/\S+|www\.\S+/gi
const INLINE_HASHTAG_RE = /#[^\s#,;!?]+/gu
const INLINE_MENTION_RE = /@[\w.\-]+/g
const TRUNCATED_TAIL_RE = /(?:[,\s]+[^\s,]{1,12})?\.{2,}\s*$|[…]+$/
const REPEAT_SEP_RE = /(?:\s*[|,;/\\]\s*){2,}/g
const DANGLING_PREFIX_RE = /^[\s\-—–|:•·,.;/\\!~+*]+/
const DANGLING_SUFFIX_RE = /[\s\-—–|:•·,;/\\~+*]+$/

const SHOPEE_PROMO_RE =
  /(^|[^\p{L}\p{N}_])(freeship(?:\s*xtra)?|free\s*ship|miễn\s*phí\s*(?:ship|vận\s*chuyển)|hỏa\s*tốc(?:\s*2h)?|ship\s*hỏa\s*tốc|giao\s*(?:hàng\s*)?nhanh(?:\s*2h)?|hàng\s*(?:có\s*)?sẵn|sẵn\s*(?:hàng|kho)|có\s*sẵn|chính\s*hãng(?:\s*100%)?|auth(?:entic)?|loại\s*1|cao\s*cấp\s*loại\s*1|giá\s*(?:rẻ|sốc|tốt|hủy\s*diệt|tại\s*xưởng|tận\s*gốc|hời)|flash\s*sale|siêu\s*sale|siêu\s*rẻ|sale\s*(?:sốc|khủng|off|\d+%)?|hot\s*trend|best\s*seller|bestseller|xả\s*kho|thanh\s*lý|voucher\s*(?:xtra|\d+k|\d+%)?|hoàn\s*xu|full\s*box|nguyên\s*seal|bảo\s*hành\s*\d+\s*(?:tháng|năm)|bh\s*\d+\s*(?:t|th|tháng|năm)|lỗi\s*1\s*đổi\s*1|1\s*đổi\s*1|đổi\s*trả\s*\d+\s*ngày|official\s*store|flagship\s*store|chính\s*thức)(?=$|[^\p{L}\p{N}_])/giu

const SHOPEE_SIZE_SPAM_RE =
  /(^|[^\p{L}\p{N}_])(đủ\s*size(?:\s*[xsml0-9\-–~/,]+)?|free\s*size|freesize|big\s*size|bigsize|size\s*(?:[xsml]{1,3}|\d{1,2})(?:\s*[-–~/,]\s*(?:[xsml]{1,3}|\d{1,2}))*|(?:từ\s*)?\d{2}\s*[-–~]\s*\d{2,3}\s*(?:kg|ký)|(?:đủ|nhiều|\d+)\s*màu)(?=$|[^\p{L}\p{N}_])/giu

const TIKTOK_NOISE_RE =
  /(^|[^\p{L}\p{N}_])(follow\s*(?:kênh|mình|em|shop|ngay)?|thả\s*tim|bấm\s*tim|tym\s*nhé|(?:ấn|bấm|nhấn|click)\s*(?:vào\s*)?giỏ(?:\s*hàng)?(?:\s*vàng)?(?:\s*(?:góc\s*trái|bên\s*dưới))?(?:\s*(?:nha|nhé))?|mua\s*(?:ngay\s*)?(?:ở|tại)\s*giỏ\s*vàng|giỏ\s*vàng(?:\s*góc\s*trái)?|link\s*(?:mua\s*)?(?:ở|tại|dưới)?\s*(?:bio|tiểu\s*sử|phần\s*bình\s*luận|cmt|comment)|tiktok\s*shop|tiktok|fyp|xuhuong|xu\s*hướng|foryou|for\s*you|learnontiktok|viral)(?=$|[^\p{L}\p{N}_])/giu

const SKU_TOKEN_RE = /^(?:(?:ms|ma|mã|sp|sku|code|no\.?)[-_.#]?)?[a-zA-Z]{1,4}[-_.]?\d{2,6}[a-zA-Z]?$/
const SPEC_UNIT_RE = /^\d+(?:[.,]\d+)?(?:ml|l|g|gr|kg|cm|mm|m|w|mah|gb|tb|mb|hz|v|a|p|k|inch|in|oz|nm|rpm)$/i
const SPEC_WHITELIST = new Set([
  'SPF15', 'SPF30', 'SPF35', 'SPF40', 'SPF50', 'SPF50+',
  'PA+', 'PA++', 'PA+++', 'PA++++', 'UV400',
  'IP54', 'IP55', 'IP65', 'IP66', 'IP67', 'IP68', 'IPX4', 'IPX5', 'IPX7', 'IPX8',
  '3G', '4G', '5G', '2K', '4K', '8K', 'HD', 'FHD', 'QHD', 'UHD',
  'LED', 'OLED', 'RGB', 'USB', 'USB2', 'USB3',
  'BHA', 'AHA', 'PHA', 'B3', 'B5', 'B6', 'B12', 'D3', 'K2', 'C10', 'C15', 'C20',
  '304', '316', 'TWS', 'ANC', 'ENC', 'PRO', 'MAX', 'MINI', 'PLUS', 'ULTRA', 'V2', 'V3',
  '720P', '1080P', '1440P', '2160P',
])

function escapeRegex(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

function stripDanglingSeparators(text: string): string {
  return text
    .replace(/\s+/g, ' ')
    .replace(REPEAT_SEP_RE, ', ')
    .replace(/\s+([,.;:!?])/g, '$1')
    .replace(DANGLING_PREFIX_RE, '')
    .replace(DANGLING_SUFFIX_RE, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

function stripSkuTokens(text: string): string {
  const kept: string[] = []
  for (const tok of text.split(/\s+/)) {
    const core = tok.replace(/^[,.;:!?—–|/\\-]+|[,.;:!?—–|/\\-]+$/g, '')
    if (!core) continue
    const upper = core.toUpperCase()
    if (SPEC_WHITELIST.has(upper) || SPEC_UNIT_RE.test(core)) {
      kept.push(tok)
      continue
    }
    const digitCount = (core.match(/\d/g) || []).length
    if (SKU_TOKEN_RE.test(core) && /[a-zA-Z]/.test(core) && digitCount >= 2) {
      continue
    }
    kept.push(tok)
  }
  return kept.join(' ')
}

export function cleanProductTitle(raw: string, shopName = ''): string {
  if (!raw || !String(raw).trim()) return ''
  let text = String(raw).normalize('NFKC')
  text = text
    .replace(URL_RE, ' ')
    .replace(DECORATIVE_RE, ' ')
    .replace(BRACKET_BLOCK_RE, ' ')
    .replace(UNCLOSED_BRACKET_RE, ' ')
    .replace(STRAY_BRACKETS_RE, ' ')
    .replace(TRUNCATED_TAIL_RE, '')

  const basicFallback = stripDanglingSeparators(text)

  const cleanShop = String(shopName || '').normalize('NFKC').replace(/\s+/g, ' ').trim()
  if (cleanShop.length >= 3) {
    text = text.replace(new RegExp(escapeRegex(cleanShop), 'gi'), ' ')
  }

  text = text
    .replace(SHOPEE_PROMO_RE, '$1 ')
    .replace(SHOPEE_SIZE_SPAM_RE, '$1 ')
  text = stripSkuTokens(text)

  const cleaned = stripDanglingSeparators(text)
  if (cleaned.length < 4 && basicFallback) return basicFallback
  return cleaned
}

export function cleanVideoDescription(raw: string, channelHandle = '', channelName = ''): string {
  if (!raw || !String(raw).trim()) return ''
  let text = String(raw).normalize('NFKC')
  text = text
    .replace(URL_RE, ' ')
    .replace(INLINE_HASHTAG_RE, ' ')
    .replace(INLINE_MENTION_RE, ' ')
    .replace(DECORATIVE_RE, ' ')
    .replace(BRACKET_BLOCK_RE, ' ')
    .replace(UNCLOSED_BRACKET_RE, ' ')
    .replace(STRAY_BRACKETS_RE, ' ')

  for (const ident of [channelHandle, channelName]) {
    const cleanId = String(ident || '').replace(/^@+/, '').normalize('NFKC').replace(/\s+/g, ' ').trim()
    if (cleanId.length >= 3) {
      text = text.replace(new RegExp(escapeRegex(cleanId), 'gi'), ' ')
    }
  }

  text = text.replace(TIKTOK_NOISE_RE, '$1 ').replace(TRUNCATED_TAIL_RE, '')
  return stripDanglingSeparators(text)
}

export function normalizeHashtags(raw: string): string[] {
  const parts = String(raw || '')
    .split(/[\s,;]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => (s.startsWith('#') ? s : `#${s}`))
    .map((s) => s.replace(/[^\p{L}\p{N}_#]/gu, ''))
    .filter((s) => s.length > 1)
  return Array.from(new Set(parts))
}

export function stripHashtags(text: string): string {
  return String(text || '')
    .replace(/#[\p{L}\p{N}_]+/gu, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

function truncateWords(text: string, maxChars: number): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  if (maxChars <= 0) return ''
  if (clean.length <= maxChars) return clean
  const tokens = clean.split(' ')
  const kept: string[] = []
  let curLen = 0
  for (const tok of tokens) {
    if (!tok) continue
    const add = kept.length === 0 ? tok.length : tok.length + 1
    if (curLen + add <= maxChars) {
      kept.push(tok)
      curLen += add
    } else {
      break
    }
  }
  if (kept.length > 0) {
    const cand = kept.join(' ').replace(DANGLING_SUFFIX_RE, '').trim()
    if (cand) return cand.slice(0, maxChars)
  }
  return clean.slice(0, maxChars).trimEnd()
}

function selectFittingHashtags(tags: string[], budget: number): string {
  if (budget <= 0 || tags.length === 0) return ''
  const kept: string[] = []
  let curLen = 0
  for (const tag of tags) {
    const add = kept.length === 0 ? tag.length : tag.length + 1
    if (curLen + add <= budget) {
      kept.push(tag)
      curLen += add
    } else {
      break
    }
  }
  return kept.join(' ')
}

export interface CaptionProductHint {
  title?: string
  custom_name?: string
  shop_name?: string
  comm_rate?: number
  sold_count?: number
}

export interface FormatCaptionInput {
  template: string
  productTitle?: string
  videoCaption?: string
  defaultHashtags?: string
  products?: CaptionProductHint[]
  shopName?: string
  channelHandle?: string
  channelName?: string
  maxLength?: number
}

export interface FormattedCaptionResult {
  text: string
  length: number
  maxLength: number
  wasTrimmed: boolean
  hashtags: string[]
}

export function formatShopeeCaption(input: FormatCaptionInput): FormattedCaptionResult {
  const maxLength = Math.max(20, Math.min(SHOPEE_CAPTION_MAX_LEN, input.maxLength ?? SHOPEE_CAPTION_MAX_LEN))
  const rawTemplate = (input.template || DEFAULT_CAPTION_TEMPLATE).replace(/\s+/g, ' ').trim()
  const defaultTags = normalizeHashtags(input.defaultHashtags ?? '')
  const tagsStr = defaultTags.join(' ')

  const prodList = Array.isArray(input.products) ? input.products : []
  let bestProdTitle = input.productTitle || ''
  let bestShopName = input.shopName || ''
  if (prodList.length > 0) {
    const sorted = [...prodList].sort(
      (a, b) => (b.comm_rate ?? 0) - (a.comm_rate ?? 0) || (b.sold_count ?? 0) - (a.sold_count ?? 0)
    )
    const top = sorted[0]
    bestProdTitle = (top.custom_name || top.title || '').trim() || bestProdTitle
    bestShopName = (top.shop_name || '').trim() || bestShopName
  }

  const cleanProd = cleanProductTitle(bestProdTitle, bestShopName)
  const cleanVid = cleanVideoDescription(input.videoCaption || '', input.channelHandle || '', input.channelName || '')

  // Rule A4: >=2 products -> prioritize cleaned video description, fallback to highest-commission Shopee product title
  const effectiveProd = prodList.length >= 2 ? (cleanVid || cleanProd) : (cleanProd || cleanVid)
  const effectiveVid = cleanVid || cleanProd

  const renderWith = (prod: string, vidCap: string, tags: string) => {
    let out = rawTemplate
    if (out.includes('{hashtags}')) {
      out = out.replace(/\{hashtags\}/gi, tags)
    } else if (tags) {
      const hasInlineTag = /#[\p{L}\p{N}_]+/u.test(out)
      if (!hasInlineTag) out = `${out} ${tags}`
    }
    out = out.replace(/\{(?:product_title|product_name)\}/gi, prod)
    out = out.replace(/\{(?:video_caption|video_desc)\}/gi, vidCap)
    return stripDanglingSeparators(out)
  }

  let candidate = renderWith(effectiveProd, effectiveVid, tagsStr)
  let wasTrimmed = false

  if (candidate.length > maxLength) {
    wasTrimmed = true
    const hasProdToken = /\{(?:product_title|product_name)\}/i.test(rawTemplate)
    const hasVidToken = /\{(?:video_caption|video_desc)\}/i.test(rawTemplate)

    const shellOnly = renderWith('', '', '')
    const primaryBody = hasProdToken ? effectiveProd : effectiveVid
    const minBodyRoom = Math.min(primaryBody.length, Math.max(45, Math.floor(maxLength / 3)))
    const maxTagRoom = Math.max(0, maxLength - shellOnly.length - minBodyRoom - (shellOnly.length > 0 ? 2 : 1))
    const fittedTags = selectFittingHashtags(defaultTags, maxTagRoom)

    const emptyDynamic = renderWith('', '', fittedTags)
    let bodyBudget = Math.max(0, maxLength - emptyDynamic.length - (emptyDynamic.length > 0 ? 1 : 0))

    if (hasProdToken || hasVidToken) {
      candidate = renderWith(
        hasProdToken ? truncateWords(effectiveProd, bodyBudget) : effectiveProd,
        hasVidToken ? truncateWords(effectiveVid, bodyBudget) : effectiveVid,
        fittedTags
      )
      let guard = 0
      while (candidate.length > maxLength && bodyBudget > 6 && guard < 16) {
        guard += 1
        bodyBudget -= Math.max(2, candidate.length - maxLength)
        candidate = renderWith(
          hasProdToken ? truncateWords(effectiveProd, Math.max(0, bodyBudget)) : effectiveProd,
          hasVidToken ? truncateWords(effectiveVid, Math.max(0, bodyBudget)) : effectiveVid,
          fittedTags
        )
      }
    }

    if (candidate.length > maxLength) {
      candidate = truncateWords(candidate, maxLength)
    }
  }

  const finalTags = Array.from(new Set(candidate.match(/#[\p{L}\p{N}_]+/gu) || []))
  return {
    text: candidate,
    length: candidate.length,
    maxLength,
    wasTrimmed,
    hashtags: finalTags,
  }
}
