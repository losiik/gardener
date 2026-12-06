import { useEffect, useState } from 'react'
import {
  ArrowDown, ArrowLeft, ArrowRight, ArrowUpRight, Camera, CircleAlert, CircleCheck, ClipboardList,
  Clock3, House, Inbox, MapPin, RefreshCw, Search, SlidersHorizontal, UserRound,
} from 'lucide-react'
import { api, dateLabel, Dialog, Empty, Problem, Status, statuses, ticketNumber, timeLabel, useLoad } from './shared'

const tabs = [
  { id: '', name: 'Все заявки', count: 'all', icon: ClipboardList },
  { id: 'new', name: 'Новые', count: 'new', icon: Inbox },
  { id: 'in_progress', name: 'В работе', count: 'in_progress', icon: Clock3 },
  { id: 'done', name: 'Выполненные', count: 'done', icon: CircleCheck },
]

const blank = { status: '', priority: '', house_id: '', performer_id: '', work_type_id: '', unassigned: false, q: '', page: 1 }

function Priority({ urgent }) {
  return urgent ? <span className="urgency"><CircleAlert size={14} /> Срочно</span> :
    <span className="normal-priority">Обычная</span>
}

function Filter({ name, label, filters, onChange, children }) {
  return <select aria-label={label} value={filters[name]} onChange={event => onChange(name, event.target.value)}>
    <option value="">{label}</option>{children}
  </select>
}

function TicketPhotos({ ticketId, source, count, title, photoLabel }) {
  if (!count) return null
  return <section className="detail-section">
    <h3>{title}</h3>
    <div className="photos">{Array.from({ length: count }, (_, index) => {
      const path = '/api/tickets/' + ticketId + '/' + source + '/' + index
      return <a href={path} key={path} target="_blank" rel="noreferrer">
        <img src={path} alt={photoLabel + ' ' + (index + 1)} loading="lazy" />
      </a>
    })}</div>
  </section>
}

function TicketDialog({ id, staff, onClose, refresh, version }) {
  const { data: ticket, error, pending } = useLoad('/tickets/' + id, version)
  const [choice, setChoice] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  useEffect(() => { setChoice(ticket?.performer_id ? String(ticket.performer_id) : '') }, [ticket])
  async function change(action, body) {
    setBusy(true)
    setProblem('')
    try {
      await api('/tickets/' + id + '/' + action, { method: 'PATCH', body })
      refresh()
    } catch (error) { setProblem(error.message) }
    finally { setBusy(false) }
  }
  const open = ticket && ['new', 'in_progress'].includes(ticket.status)
  return <Dialog title={'Заявка ' + ticketNumber(id)} onClose={onClose}>
    <div className="dialog-body">
      <Problem>{error || problem}</Problem>
      {pending && !ticket && <p role="status">Загрузка заявки…</p>}
      {ticket && <>
        <div className="detail-top"><Status value={ticket.status} /><Priority urgent={ticket.priority === 'urgent'} /></div>
        <h3>{ticket.work_type}</h3>
        <p className="description">{ticket.description}</p>
        <dl className="facts">
          <div><dt><UserRound size={16} /> Житель</dt><dd>{ticket.resident}</dd></div>
          <div><dt><MapPin size={16} /> Место</dt><dd>{ticket.location}</dd></div>
          <div><dt><Clock3 size={16} /> Поступила</dt><dd>{dateLabel(ticket.created_at)}, {timeLabel(ticket.created_at)}</dd></div>
          {ticket.has_location && <div><dt>Геопозиция</dt><dd><a target="_blank" rel="noreferrer"
            href={'https://www.openstreetmap.org/?mlat=' + ticket.latitude + '&mlon=' + ticket.longitude +
              '#map=18/' + ticket.latitude + '/' + ticket.longitude}>Открыть на карте <ArrowUpRight size={14} /></a></dd></div>}
        </dl>
        <TicketPhotos ticketId={id} source="photos" count={ticket.photo_count}
          title="Фотографии заявки" photoLabel="Фото к заявке," />
        <TicketPhotos ticketId={id} source="report-photos" count={ticket.report_photo_count}
          title="Фотоотчёт о выполнении" photoLabel="Фото из отчёта," />
        <section className="detail-section">
          <h3>Исполнитель</h3>
          {ticket.delivery_failed && <Problem>Telegram не доставил уведомление назначенному исполнителю.</Problem>}
          {open ? <form className="assignment" onSubmit={event => {
            event.preventDefault()
            change('assignment', { performer_id: choice ? Number(choice) : null })
          }}>
            <select aria-label="Исполнитель" value={choice} disabled={busy} onChange={event => setChoice(event.target.value)}>
              <option value="">Без исполнителя</option>
              {ticket.performer_id && !staff.some(person => person.id === ticket.performer_id && person.active) &&
                <option value={ticket.performer_id} disabled>{ticket.performer} · отключён</option>}
              {staff.filter(person => person.active).map(person => <option key={person.id} value={person.id}>
                {person.name}{person.kind === 'contractor' ? ' · подрядчик' : !person.telegram ? ' · без Telegram' : ''}
              </option>)}
            </select>
            <button className="button" disabled={busy || choice === String(ticket.performer_id ?? '')}>Сохранить</button>
          </form> : <p>{ticket.performer || 'Без исполнителя'}</p>}
        </section>
        {open && <section className="detail-section">
          <h3>Статус заявки</h3>
          <div className="actions">
            {ticket.status === 'new' && <button className="button primary" disabled={busy || !ticket.performer_id}
              onClick={() => change('status', { status: 'in_progress' })}>Взять в работу</button>}
            {ticket.status === 'in_progress' && <button className="button primary" disabled={busy}
              onClick={() => change('status', { status: 'done' })}>Отметить выполненной</button>}
            <button className="button" disabled={busy} onClick={() => change('status', { status: 'cancelled' })}>
              Отменить заявку
            </button>
          </div>
        </section>}
        <section className="detail-section">
          <h3>История</h3>
          <ol className="history">
            {ticket.history.map((event, index) => <li key={index}>
              <strong>{event.text}</strong><small>{event.actor} · {dateLabel(event.at)}, {timeLabel(event.at)}</small>
            </li>)}
          </ol>
        </section>
      </>}
    </div>
  </Dialog>
}

export function Tickets() {
  const [filters, setFilters] = useState(blank)
  const [version, setVersion] = useState(0)
  const [ticketId, openTicket] = useState(null)
  const [advanced, setAdvanced] = useState(false)
  const params = new URLSearchParams(Object.entries(filters).filter(([, value]) => value))
  const { data, error, pending } = useLoad('/tickets?' + params, version)
  const houses = useLoad('/directory/houses', version)
  const staff = useLoad('/directory/staff', version)
  const contractors = useLoad('/directory/contractors', version)
  const types = useLoad('/directory/work-types', version)
  const people = [...(staff.data || []), ...(contractors.data || [])]
  const change = (field, value) => setFilters(current => ({ ...current, page: 1, [field]: value }))
  const refresh = () => setVersion(value => value + 1)
  useEffect(() => {
    const timer = setInterval(() => { if (!ticketId && document.visibilityState === 'visible') refresh() }, 20000)
    return () => clearInterval(timer)
  }, [ticketId])
  const filtering = Object.keys(blank).some(field => field !== 'page' && filters[field] !== blank[field])
  return <>
    <header className="page-header">
      <div><h1>Журнал заявок</h1><p>Обращения жителей и ход работ по посёлку</p></div>
      <button className="button refresh" onClick={refresh} disabled={pending}><RefreshCw size={16} /> Обновить</button>
    </header>
    <div className="summary" aria-label="Заявки по статусам">
      {tabs.map(({ id, icon: Icon, name, count }) => <button key={count}
        className={'summary-item summary-' + count}
        aria-pressed={!filters.unassigned && filters.status === id}
        onClick={() => setFilters(current => ({ ...current, status: id, unassigned: false, page: 1 }))}>
        <span className="summary-icon"><Icon size={19} /></span>
        <span><span className="summary-label">{name}</span>
          <strong>{data ? data.counts[count] || 0 : '—'}</strong></span>
      </button>)}
    </div>
    <section className="queue" aria-labelledby="queue-title">
      <header className="queue-header">
        <h2 id="queue-title">Список заявок {data && <span>{data.total}</span>}</h2>
        <button className="button subtle" aria-pressed={filters.unassigned}
          onClick={() => setFilters(current => ({ ...current, status: '', unassigned: !current.unassigned, page: 1 }))}>
          <CircleAlert size={16} /> Без исполнителя {data?.counts.unassigned > 0 && <b>{data.counts.unassigned}</b>}
        </button>
      </header>
      <div className="toolbar">
        <label className="search"><Search size={17} /><input aria-label="Поиск заявок" value={filters.q} maxLength={160}
          placeholder="Номер, адрес или описание" onChange={event => change('q', event.target.value)} /></label>
        <Filter name="status" label="Все статусы" filters={filters} onChange={(_, value) =>
          setFilters(current => ({ ...current, status: value, unassigned: false, page: 1 }))}>
          {Object.entries(statuses).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </Filter>
        <Filter name="priority" label="Любая срочность" filters={filters} onChange={change}>
          <option value="urgent">Срочные</option><option value="normal">Обычные</option>
        </Filter>
        <button className="button" onClick={() => setAdvanced(value => !value)} aria-expanded={advanced}>
          <SlidersHorizontal size={16} /> Ещё фильтры
        </button>
      </div>
      {advanced && <div className="toolbar extra-filters">
        <Filter name="house_id" label="Все дома" filters={filters} onChange={change}>
          {houses.data?.map(house => <option key={house.id} value={house.id}>{house.address}</option>)}
        </Filter>
        <Filter name="performer_id" label="Все исполнители" filters={filters} onChange={change}>
          {people.map(person => <option key={person.id} value={person.id}>{person.name}</option>)}
        </Filter>
        <Filter name="work_type_id" label="Все виды работ" filters={filters} onChange={change}>
          {types.data?.map(type => <option key={type.id} value={type.id}>{type.name}</option>)}
        </Filter>
        {filtering && <button className="button subtle" onClick={() => setFilters(blank)}>Сбросить фильтры</button>}
        <Problem>{houses.error || staff.error || contractors.error || types.error}</Problem>
      </div>}
      {error && <div className="table-message"><Problem>{error}</Problem><button className="button" onClick={refresh}>Повторить</button></div>}
      {pending && !data && !error && <div className="table-message" role="status">Загрузка заявок…</div>}
      {data && !data.items.length && <Empty title={filtering ? 'Заявки не найдены' : 'Заявок пока нет'}>
        {filtering ? <button className="button" onClick={() => setFilters(blank)}>Сбросить фильтры</button> :
          <p>Здесь появятся обращения, отправленные через Telegram.</p>}
      </Empty>}
      {data?.items.length > 0 && <>
        <table className="records tickets-table">
          <thead><tr><th scope="col">Заявка</th><th scope="col">Место и житель</th><th scope="col">Срочность</th>
            <th scope="col">Статус</th><th scope="col">Исполнитель</th>
            <th scope="col" aria-sort="descending"><span className="with-icon">Поступила <ArrowDown size={13} /></span></th>
          </tr></thead>
          <tbody>{data.items.map(ticket => <tr key={ticket.id}>
            <td><button className="ticket-link" onClick={() => openTicket(ticket.id)}>
              <span className="ticket-no">{ticketNumber(ticket.id)} · {ticket.work_type}</span>
              <strong>{ticket.description}</strong>
            </button></td>
            <td><span className="with-icon location">{ticket.place === 'home' ? <House size={14} /> : <MapPin size={14} />}
              <span>{ticket.location}</span></span><small>{ticket.resident}</small></td>
            <td><Priority urgent={ticket.priority === 'urgent'} /></td>
            <td><Status value={ticket.status} /></td>
            <td>{ticket.performer ? <span>{ticket.performer}{ticket.performer_kind === 'contractor' && <small>Подрядчик</small>}</span> :
              <span className="muted">Не назначен</span>}</td>
            <td className="date-cell"><span>{dateLabel(ticket.created_at)}</span><small>{timeLabel(ticket.created_at)}
              {ticket.photo_count > 0 && <Camera size={13} aria-label={ticket.photo_count + ' фото'} />}</small></td>
          </tr>)}</tbody>
        </table>
        <footer className="queue-footer"><span>Страница {data.page} из {data.pages}</span>
          <div><button type="button" className="icon-button" aria-label="Предыдущая страница" disabled={data.page <= 1}
            onClick={() => change('page', data.page - 1)}><ArrowLeft size={17} /></button>
          <button type="button" className="icon-button" aria-label="Следующая страница" disabled={data.page >= data.pages}
            onClick={() => change('page', data.page + 1)}><ArrowRight size={17} /></button></div>
        </footer>
      </>}
    </section>
    {ticketId && <TicketDialog id={ticketId} staff={people} onClose={() => openTicket(null)} refresh={refresh} version={version} />}
  </>
}
