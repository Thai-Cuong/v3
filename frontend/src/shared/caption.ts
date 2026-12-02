export const SHOPEE_CAPTION_MAX_LEN = 150

export const DEFAULT_CAPTION_TEMPLATE = '{product_name} — xem ngay giỏ hàng góc trái {hashtags}'
export const DEFAULT_HASHTAGS = '#shopeevideo #review #sanphamhay'

export function normalizeHashtags(raw: string): string[] {
  const parts = String(raw || '')
    .split(/[\s,]+/)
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

function smartTrimText(text: string, maxChars: number): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  if (maxChars <= 0) return ''
  if (clean.length <= maxChars) return clean
  if (maxChars <= 3) return clean.slice(0, maxChars)
  const slice = clean.slice(0, maxChars - 1).trimEnd()
  const lastSpace = slice.lastIndexOf(' ')
  const cut = lastSpace >= Math.floor((maxChars - 1) * 0.55) ? slice.slice(0, lastSpace).trimEnd() : slice
  return `${cut}…`
}

export interface FormatCaptionInput {
  template: string
  productTitle?: string
  videoCaption?: string
  defaultHashtags?: string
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

  const cleanVideoCap = stripHashtags(input.videoCaption || '')
  const rawProductTitle = (input.productTitle || cleanVideoCap || '').replace(/\s+/g, ' ').trim()
  const rawVideoCaption = (cleanVideoCap || rawProductTitle).replace(/\s+/g, ' ').trim()

  const renderWith = (prod: string, vidCap: string, tags: string) => {
    let out = rawTemplate
    if (out.includes('{hashtags}')) {
      out = out.replace(/\{hashtags\}/g, tags)
    } else if (tags) {
      const hasInlineTag = /#[\p{L}\p{N}_]+/u.test(out)
      if (!hasInlineTag) out = `${out} ${tags}`
    }
    out = out.replace(/\{(?:product_title|product_name)\}/g, prod)
    out = out.replace(/\{(?:video_caption|video_desc)\}/g, vidCap)
    return out
      .replace(/\s+([—–\-|,.:;!?])/g, ' $1')
      .replace(/^[—–\-|,:;\s]+/, '')
      .replace(/\s{2,}/g, ' ')
      .trim()
  }

  let candidate = renderWith(rawProductTitle, rawVideoCaption, tagsStr)
  let wasTrimmed = false

  if (candidate.length > maxLength) {
    wasTrimmed = true
    const hasProdToken =
      rawTemplate.includes('{product_title}') || rawTemplate.includes('{product_name}')
    const hasVidToken =
      rawTemplate.includes('{video_caption}') || rawTemplate.includes('{video_desc}')

    const emptyDynamic = renderWith('', '', tagsStr)
    const available = maxLength - emptyDynamic.length - (emptyDynamic.length > 0 ? 1 : 0)

    if ((hasProdToken || hasVidToken) && available > 8) {
      const nextProd = hasProdToken ? smartTrimText(rawProductTitle, available) : rawProductTitle
      const nextVid = hasVidToken ? smartTrimText(rawVideoCaption, available) : rawVideoCaption
      candidate = renderWith(nextProd, nextVid, tagsStr)
    }

    let guard = 0
    let prodBudget = Math.max(0, available)
    while (candidate.length > maxLength && (hasProdToken || hasVidToken) && prodBudget > 6 && guard < 20) {
      guard += 1
      prodBudget -= Math.max(2, candidate.length - maxLength)
      const nextProd = hasProdToken ? smartTrimText(rawProductTitle, Math.max(0, prodBudget)) : rawProductTitle
      const nextVid = hasVidToken ? smartTrimText(rawVideoCaption, Math.max(0, prodBudget)) : rawVideoCaption
      candidate = renderWith(nextProd, nextVid, tagsStr)
    }

    if (candidate.length > maxLength && defaultTags.length > 0) {
      const keptTags = [...defaultTags]
      while (candidate.length > maxLength && keptTags.length > 0) {
        keptTags.pop()
        candidate = renderWith(
          hasProdToken ? smartTrimText(rawProductTitle, Math.max(0, prodBudget)) : rawProductTitle,
          hasVidToken ? smartTrimText(rawVideoCaption, Math.max(0, prodBudget)) : rawVideoCaption,
          keptTags.join(' ')
        )
      }
    }

    if (candidate.length > maxLength) {
      candidate = smartTrimText(candidate, maxLength)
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
