// Mirrors app/schemas/application_api.py; extra response fields are allowed.
export type Light = 'green' | 'yellow' | 'red' | 'undetermined'
export type Category = 'А' | 'Б' | 'В'
export const CATEGORY_LABELS = { А: 'А', Б: 'Б', В: 'В', undetermined: 'не определена' } as const
export const REVIEW_REASON_LABELS: Record<string, string> = {
  DRUG_NOT_FOUND: 'Препарат не найден в справочнике.',
  DRUG_AMBIGUOUS: 'Препарат сопоставлен неоднозначно.',
  DIAGNOSIS_NOT_FOUND: 'Диагноз не найден в справочнике.',
  NO_RULE_FOR_PAIR: 'Для пары препарат — диагноз нет правила.',
  LOW_CONFIDENCE: 'Недостаточная уверенность сопоставления.',
  CONFLICTING_CATEGORIES: 'Получены разные категории для диагнозов препарата.',
  AI_INPUT_INCOMPLETE: 'Для анализа недостаточно исходных данных.',
  AI_UNAVAILABLE: 'ИИ временно недоступен; требуется проверка специалистом.',
  AI_TIMEOUT: 'ИИ не успел завершить обработку; требуется проверка специалистом.',
  AI_INVALID_RESPONSE: 'Не удалось подтвердить результат ИИ; требуется проверка специалистом.',
  AI_PRELIMINARY: 'Категория предложена ИИ и требует подтверждения специалистом.',
  AI_REVIEW_REQUIRED: 'Результат ИИ требует проверки специалистом.',
}
export function reviewReasonLabel(reason?: string | null): string {
  return reason && Object.hasOwn(REVIEW_REASON_LABELS, reason)
    ? REVIEW_REASON_LABELS[reason] : 'Причина требует уточнения специалистом.'
}
export type Issue = {
  level: string; code: string; message: string; row?: number | null; column?: string | null
}
export type CheckDetails = {
  item_id?: string | null
  diagnosis_id?: string | null
  diagnosis: string
  category?: Category | null
  category_label?: string | null
  source?: string | null
  reference_version?: string | null
  comment?: string | null
  needs_review: boolean
  review_reason?: string | null
}
export type ItemDetails = {
  row_number: number
  drug_name?: string | null
  mnn?: string | null
  match_confidence?: number | null
  amount?: string | null
  checks: CheckDetails[]
}
export type ApplicationCard = {
  application: {
    id: string
    filename: string
    status: 'uploaded' | 'parsed' | 'analyzed' | 'error'
    traffic_light?: Light | null
    requires_review: boolean
    created_at: string
    summary?: string | null
    reference_name?: string | null
    reference_is_synthetic?: boolean | null
    age_group?: 'adult' | 'child' | null
    warning_message?: string | null
    category_shares?: Record<string, number> | null
  }
  disclaimer: string
  diagnoses: string[]
  items: ItemDetails[]
  issues: Issue[]
}
export const CONTRACT_ERROR = 'Сервер вернул ответ в неподдерживаемом формате. Не удалось показать результат. Обратитесь к администратору.'
export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
const isString = (value: unknown): value is string => typeof value === 'string'
const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const optionalString = (value: unknown) => value == null || isString(value)
const optionalNumber = (value: unknown) => value == null || isNumber(value)
const oneOf = (value: unknown, choices: readonly string[]) => isString(value) && choices.includes(value)
const isDecimal = (value: unknown) => value == null ||
  (isString(value) && /^[+-]?\d+(\.\d+)?$/.test(value) && Number.isFinite(Number(value)))
export function isIssue(value: unknown): value is Issue {
  return isRecord(value) && isString(value.level) && isString(value.code) &&
    isString(value.message) && (value.row == null || Number.isInteger(value.row)) && optionalString(value.column)
}
function isCheck(value: unknown): value is CheckDetails {
  return isRecord(value) && isString(value.diagnosis) &&
    (value.category == null || oneOf(value.category, ['А', 'Б', 'В'])) &&
    ['category_label', 'source', 'reference_version', 'comment', 'review_reason']
      .every(key => optionalString(value[key])) && typeof value.needs_review === 'boolean'
}
function isItem(value: unknown): value is ItemDetails {
  return isRecord(value) && Number.isInteger(value.row_number) &&
    optionalString(value.drug_name) && optionalString(value.mnn) &&
    optionalNumber(value.match_confidence) && isDecimal(value.amount) &&
    Array.isArray(value.checks) && value.checks.every(isCheck)
}
export type ApplicationEntry = Pick<ApplicationCard['application'],
  'id' | 'filename' | 'created_at' | 'status' | 'traffic_light' | 'requires_review'>

function isApplicationEntry(app: unknown): app is ApplicationEntry & Record<string, unknown> {
  return isRecord(app) && isString(app.id) && isString(app.filename) && isString(app.created_at) &&
      oneOf(app.status, ['uploaded', 'parsed', 'analyzed', 'error']) &&
      (app.traffic_light == null || oneOf(app.traffic_light, ['green', 'yellow', 'red', 'undetermined'])) &&
      typeof app.requires_review === 'boolean'
}
export function parseApplicationList(value: unknown): ApplicationEntry[] {
  if (Array.isArray(value) && value.every(isApplicationEntry)) return value
  throw new Error(CONTRACT_ERROR)
}
export function parseApplicationCard(value: unknown): ApplicationCard {
  if (isRecord(value) && isRecord(value.application)) {
    const app = value.application
    if (isApplicationEntry(app) && optionalString(app.summary) &&
      optionalString(app.reference_name) &&
      (app.reference_is_synthetic == null || typeof app.reference_is_synthetic === 'boolean') &&
      (app.age_group == null || oneOf(app.age_group, ['adult', 'child'])) &&
      optionalString(app.warning_message) && (app.category_shares == null ||
        (isRecord(app.category_shares) && Object.values(app.category_shares).every(isNumber))) &&
      isString(value.disclaimer) && Array.isArray(value.diagnoses) && value.diagnoses.every(isString) &&
      Array.isArray(value.items) && value.items.every(isItem) &&
      Array.isArray(value.issues) && value.issues.every(isIssue)) return value as ApplicationCard
  }
  throw new Error(CONTRACT_ERROR)
}
