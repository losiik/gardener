import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ClipboardList, Hammer, House, Users, BriefcaseBusiness, Tags, X, CircleAlert } from 'lucide-react'

export const sections = [
  { id: 'tickets', title: 'Журнал заявок', label: 'Заявки', icon: ClipboardList },
  { id: 'residents', title: 'Жители', label: 'Жители', icon: Users, add: 'Добавить жителя' },
  { id: 'staff', title: 'Исполнители', label: 'Исполнители', icon: Hammer, add: 'Добавить исполнителя' },
  { id: 'contractors', title: 'Подрядчики', label: 'Подрядчики', icon: BriefcaseBusiness, add: 'Добавить подрядчика' },
  { id: 'houses', title: 'Дома', label: 'Дома', icon: House, add: 'Добавить дом' },
  { id: 'work-types', title: 'Виды работ', label: 'Виды работ', icon: Tags, add: 'Добавить вид работ' },
]

export const statuses = { new: 'Новая', in_progress: 'В работе', done: 'Выполнена', cancelled: 'Отменена' }

export async function api(path, { method = 'GET', body, signal } = {}) {
  const response = await fetch('/api' + path, {
    method, signal,
    headers: method === 'GET' ? {} : { 'Content-Type': 'application/json', 'X-Gardener-Request': '1' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) {
    if (response.status === 401 && path !== '/login' && path !== '/me') {
      window.dispatchEvent(new Event('gardener-logout'))
    }
    throw new Error(typeof data.detail === 'string' ? data.detail :
      Array.isArray(data.detail) ? 'Проверьте обязательные поля и длину введённых данных.' :
      'Не удалось выполнить запрос. Попробуйте ещё раз.')
  }
  return data
}

export function useLoad(path, version) {
  const [state, set] = useState({ data: null, error: '', pending: true })
  useEffect(() => {
    const controller = new AbortController()
    set(previous => ({ ...previous, pending: true, error: '' }))
    api(path, { signal: controller.signal }).then(
      data => set({ data, error: '', pending: false }),
      error => { if (error.name !== 'AbortError') set({ data: null, error: error.message, pending: false }) },
    )
    return () => controller.abort()
  }, [path, version])
  return state
}

const dateFormat = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short' })
const timeFormat = new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit' })
export const dateLabel = value => dateFormat.format(new Date(value))
export const timeLabel = value => timeFormat.format(new Date(value))
export const ticketNumber = id => '№ ' + String(id).padStart(3, '0')

export function Status({ value }) {
  return <span className={'status status-' + value}><span />{statuses[value]}</span>
}

export function Problem({ children }) {
  return children && <p className="problem" role="alert"><CircleAlert size={16} /> {children}</p>
}

export function Empty({ icon: Icon = ClipboardList, title, children }) {
  return <div className="empty"><span><Icon size={23} /></span><strong>{title}</strong>{children}</div>
}

export function Dialog({ title, onClose, children, initialFocusRef }) {
  const ref = useRef(null)
  const backdropPress = useRef(false)
  const titleId = useId()
  useLayoutEffect(() => {
    const dialog = ref.current
    dialog.showModal()
    initialFocusRef?.current?.focus()
    return () => dialog.close()
  }, [initialFocusRef])
  return (
    <dialog ref={ref} className="dialog-window" aria-labelledby={titleId}
      onCancel={event => { event.preventDefault(); onClose() }}
      onPointerDown={event => { backdropPress.current = event.target === event.currentTarget }}
      onClick={event => { if (backdropPress.current && event.target === event.currentTarget) onClose() }}>
      <article>
        <header className="dialog-header">
          <h2 id={titleId}>{title}</h2>
          <button type="button" className="icon-button" onClick={onClose} aria-label="Закрыть"><X size={22} /></button>
        </header>
        {children}
      </article>
    </dialog>
  )
}
