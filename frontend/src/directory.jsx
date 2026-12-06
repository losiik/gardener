import { useEffect, useId, useRef, useState } from 'react'
import { Copy, Pencil, Plus, Search, Send, X } from 'lucide-react'
import { api, Dialog, Empty, Problem, useLoad } from './shared'

const descriptions = {
  residents: 'Жители посёлка, их дома и подключение к Telegram',
  staff: 'Сотрудники, которым автоматически назначаются заявки',
  contractors: 'Контакты внешних подрядчиков и виды работ',
  houses: 'Адреса домов для привязки жителей и заявок',
  'work-types': 'Категории, которые жители выбирают при подаче заявки',
}

const houseEntry = {
  section: 'houses', field: 'address', label: 'Адрес дома', maxLength: 240,
  add: 'Добавить дом', cancel: 'Отменить добавление дома',
}
const workTypeEntry = {
  section: 'work-types', field: 'name', label: 'Название вида работ', maxLength: 100,
  add: 'Добавить вид работ', cancel: 'Отменить добавление вида работ',
}

function mergeEntries(records, added) {
  const list = records || []
  return [...list, ...added.filter(entry => !list.some(record => record.id === entry.id))]
}

function DirectoryEditor({ section, record, houses, types, onEntryAdded, onClose, onSave, onDelete }) {
  const [values, setValues] = useState({
    name: record?.name || '', address: record?.address || '', contact: record?.contact || '',
    house_id: record?.house_id || '', work_type_ids: record?.work_type_ids || [], active: record?.active ?? true,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [entryText, setEntryText] = useState(null)
  const [entryBusy, setEntryBusy] = useState(false)
  const [entryError, setEntryError] = useState('')
  const [confirmDelete, setConfirmDelete] = useState(false)
  const keepRecordButton = useRef(null)
  const entryInputId = useId()
  const entryToggle = useRef(null)
  const isHome = section.id === 'houses'
  const isResident = section.id === 'residents'
  const isWorker = ['staff', 'contractors'].includes(section.id)
  const entryForm = isResident ? houseEntry : workTypeEntry
  const update = (key, value) => setValues(current => ({ ...current, [key]: value }))
  const path = '/directory/' + section.id + (record ? '/' + record.id : '')

  function closeEntryEditor() {
    setEntryText(null)
    setEntryError('')
    requestAnimationFrame(() => entryToggle.current?.focus())
  }

  async function addEntry() {
    const text = entryText?.trim()
    if (!text || entryBusy || busy) return
    setEntryBusy(true)
    setEntryError('')
    try {
      const entry = await api('/directory/' + entryForm.section, { method: 'POST', body: { [entryForm.field]: text } })
      onEntryAdded(entryForm.section, entry)
      if (isResident) {
        update('house_id', entry.id)
      } else {
        setValues(current => ({ ...current, work_type_ids: [...current.work_type_ids, entry.id] }))
      }
      closeEntryEditor()
    } catch (problem) { setEntryError(problem.message) }
    finally { setEntryBusy(false) }
  }

  const saveBlocked = busy || entryBusy || Boolean(entryText?.trim()) || (isResident && !houses.length)
  async function submit(event) {
    event.preventDefault()
    if (saveBlocked) return
    setBusy(true)
    setError('')
    let body = isHome ? { address: values.address } : { name: values.name, active: values.active }
    if (isResident) body.house_id = Number(values.house_id)
    if (isWorker) body = { ...body, contact: values.contact, work_type_ids: values.work_type_ids }
    try {
      const saved = await api(path, { method: record ? 'PATCH' : 'POST', body })
      onSave(saved)
    } catch (problem) { setError(problem.message) }
    finally { setBusy(false) }
  }

  function cancelDelete() {
    if (busy) return
    setError('')
    setConfirmDelete(false)
  }

  async function deleteRecord() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api(path, { method: 'DELETE' })
      onDelete(record.id)
    } catch (problem) { setError(problem.message) }
    finally { setBusy(false) }
  }

  if (confirmDelete) {
    return <Dialog key="confirm-delete" title="Вы точно хотите удалить запись?" onClose={cancelDelete}
      initialFocusRef={keepRecordButton}>
      <div className="dialog-body edit-form">
        <p>{record.name || record.address}</p>
        <Problem>{error}</Problem>
        <div className="actions">
          <button ref={keepRecordButton} className="button" type="button" disabled={busy} onClick={cancelDelete}>Нет</button>
          <button className="button danger" type="button" disabled={busy} onClick={deleteRecord}>
            {busy ? 'Удаляем…' : 'Да'}
          </button>
        </div>
      </div>
    </Dialog>
  }

  const inlineEditor = entryText === null ? <button className="button subtle" type="button" ref={entryToggle}
    disabled={busy} onClick={() => setEntryText('')}>
    <Plus size={16} /> {entryForm.add}
  </button> : <div className="directory-entry-create">
    <label htmlFor={entryInputId}>{entryForm.label}</label>
    <div className="directory-entry-fields">
      <input autoFocus id={entryInputId} maxLength={entryForm.maxLength} value={entryText} disabled={entryBusy}
        onChange={event => { setEntryText(event.target.value); setEntryError('') }}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
            event.preventDefault()
            addEntry()
          }
        }} />
      <button className="button" type="button" disabled={!entryText.trim() || entryBusy || busy} onClick={addEntry}>
        {entryBusy ? 'Добавляем…' : 'Добавить'}
      </button>
      <button className="icon-button" type="button" disabled={entryBusy}
        aria-label={entryForm.cancel} onClick={closeEntryEditor}><X size={17} /></button>
    </div>
    <Problem>{entryError}</Problem>
  </div>

  return <Dialog key="edit" title={record ? 'Редактировать запись' : section.add} onClose={onClose}>
    <form className="dialog-body edit-form" onSubmit={submit}>
      <Problem>{error}</Problem>
      {isHome ? <label>Адрес дома
        <input autoFocus required maxLength={240} value={values.address} onChange={event => update('address', event.target.value)} />
      </label> : <label>{section.id === 'work-types' || section.id === 'contractors' ? 'Название' : 'Имя и фамилия'}
        <input autoFocus required maxLength={section.id === 'work-types' ? 100 : 160}
          value={values.name} onChange={event => update('name', event.target.value)} />
      </label>}
      {isResident && <div className="house-field">
        <label>Дом
          <select value={values.house_id} onChange={event => update('house_id', event.target.value)} required>
            <option value="">Выберите дом</option>
            {houses.map(house => <option value={house.id} key={house.id}>{house.address}</option>)}
          </select>
        </label>
        {inlineEditor}
      </div>}
      {isWorker && <>
        <label>Контакты
          <input maxLength={240} value={values.contact} onChange={event => update('contact', event.target.value)} />
        </label>
        <fieldset><legend>Виды работ</legend>
          {types.map(type => <label className="checkbox" key={type.id}>
            <input type="checkbox" checked={values.work_type_ids.includes(type.id)} onChange={event =>
              update('work_type_ids', event.target.checked ? [...values.work_type_ids, type.id] :
                values.work_type_ids.filter(id => id !== type.id))} />
            {type.name}{!type.active && ' · отключён'}
          </label>)}
          {inlineEditor}
        </fieldset>
      </>}
      {!isHome && <label className="checkbox">
        <input type="checkbox" checked={values.active} onChange={event => update('active', event.target.checked)} />
        Запись активна
      </label>}
      <div className="actions directory-editor-actions">
        <button className="button primary" disabled={saveBlocked}>Сохранить</button>
        <button className="button" type="button" onClick={onClose}>Отмена</button>
        {record && <button className="button danger-text" type="button" disabled={busy || entryBusy}
          onClick={() => { setError(''); setConfirmDelete(true) }}>Удалить</button>}
      </div>
    </form>
  </Dialog>
}

function InviteDialog({ section, person, autoCreate = false, onClose }) {
  const [data, setData] = useState(null)
  const [busy, setBusy] = useState(autoCreate)
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const pending = useRef(null)

  useEffect(() => {
    if (!busy) return
    let visible = true
    const path = '/directory/' + section + '/' + person.id + '/invite'
    pending.current ??= api(path, { method: 'POST' })
    pending.current.then(
      result => { if (visible) setData(result) },
      problem => { if (visible) setError(problem.message) },
    ).finally(() => {
      if (visible) {
        pending.current = null
        setBusy(false)
      }
    })
    return () => { visible = false }
  }, [busy, section, person.id])

  return <Dialog title="Приглашение в Telegram" onClose={onClose}>
    <div className="dialog-body edit-form">
      <h3>{person.name}</h3>
      <p className="muted">Приглашение действует 48 часов и подключает одну учётную запись.</p>
      <Problem>{error}</Problem>
      {data ? <>
        <label>{data.link ? 'Ссылка-приглашение' : 'Команда для чата с ботом'}
          <input readOnly value={data.link || data.command} onFocus={event => event.target.select()} />
        </label>
        <button className="button" onClick={async () => {
          try { await navigator.clipboard.writeText(data.link || data.command); setCopied(true) }
          catch { setError('Выделите и скопируйте приглашение из поля.') }
        }}><Copy size={16} /> {copied ? 'Скопировано' : 'Скопировать'}</button>
      </> : <button className="button primary" disabled={busy} onClick={() => { setError(''); setBusy(true) }}>
        <Send size={16} /> {busy ? 'Создаём приглашение…' : 'Создать приглашение'}
      </button>}
    </div>
  </Dialog>
}

export function Directory({ section }) {
  const [version, setVersion] = useState(0)
  const [editor, setEditor] = useState(false)
  const [invite, setInvite] = useState(null)
  const [search, setSearch] = useState('')
  const [addedEntries, setAddedEntries] = useState({ houses: [], 'work-types': [] })
  const { data, error, pending } = useLoad('/directory/' + section.id, version)
  const houses = useLoad('/directory/houses', version)
  const types = useLoad('/directory/work-types', version)
  const isHome = section.id === 'houses'
  const isResident = section.id === 'residents'
  const isWorker = ['staff', 'contractors'].includes(section.id)
  const telegram = isResident || section.id === 'staff'
  const rows = data?.filter(record => [record.name, record.address, record.contact, ...(record.work_types || [])]
    .filter(Boolean).join(' ').toLocaleLowerCase('ru').includes(search.trim().toLocaleLowerCase('ru'))) || []
  const heading = isHome ? 'Адрес' : section.id === 'work-types' || section.id === 'contractors' ? 'Название' : 'Имя'

  function finishEdit(person) {
    if (editor === true && isResident && person.active) {
      setInvite({ person, autoCreate: true })
    }
    setEditor(false)
    setVersion(current => current + 1)
  }

  function finishDelete(id) {
    if (section.id in addedEntries) {
      setAddedEntries(current => ({ ...current, [section.id]: current[section.id].filter(entry => entry.id !== id) }))
    }
    setEditor(false)
    setVersion(current => current + 1)
  }

  return <>
    <header className="page-header">
      <div><h1>{section.title}</h1><p>{descriptions[section.id]}</p></div>
      <button className="button primary" onClick={() => setEditor(true)}><Plus size={18} /> {section.add}</button>
    </header>
    <section className="queue" aria-label={section.title}>
      <div className="toolbar">
        <label className="search"><Search size={17} /><input aria-label={'Поиск, ' + section.title}
          value={search} placeholder="Поиск по справочнику" onChange={event => setSearch(event.target.value)} /></label>
      </div>
      <div className={error ? 'table-message' : ''}><Problem>{error}</Problem></div>
      {pending && !data && <div className="table-message" role="status">Загрузка справочника…</div>}
      {data && !rows.length && <Empty icon={section.icon} title={search ? 'Записи не найдены' : 'Записей пока нет'}>
        {search && <button className="button" onClick={() => setSearch('')}>Очистить поиск</button>}
      </Empty>}
      {rows.length > 0 && <table className="records directory-table">
        <thead><tr>
          <th scope="col">{heading}</th>
          {isResident && <th scope="col">Дом</th>}
          {isWorker && <><th scope="col">Виды работ</th><th scope="col">Контакты</th></>}
          {telegram && <th scope="col">Telegram</th>}
          {!isHome && <th scope="col">Статус</th>}
          <th scope="col"><span className="sr-only">Действия</span></th>
        </tr></thead>
        <tbody>{rows.map(record => <tr key={record.id}>
          <td><strong>{isHome ? record.address : record.name}</strong></td>
          {isResident && <td>{record.address}</td>}
          {isWorker && <><td>{record.work_types.join(', ') || '—'}</td><td>{record.contact || '—'}</td></>}
          {telegram && <td><span className={record.telegram ? 'connected' : 'muted'}>
            {record.telegram ? 'Подключён' : 'Не подключён'}</span></td>}
          {!isHome && <td>{record.active ? 'Активна' : 'Отключена'}</td>}
          <td><div className="row-actions">
            {telegram && record.active && !record.telegram && <button className="icon-button" title="Пригласить в Telegram"
              aria-label={'Пригласить в Telegram, ' + record.name} onClick={() => setInvite({ person: record })}><Send size={17} /></button>}
            <button className="icon-button" title="Редактировать" aria-label={'Редактировать, ' + (record.name || record.address)}
              onClick={() => setEditor(record)}><Pencil size={16} /></button>
          </div></td>
        </tr>)}</tbody>
      </table>}
    </section>
    {editor && <DirectoryEditor section={section} record={editor === true ? null : editor}
      houses={mergeEntries(houses.data, addedEntries.houses)} types={mergeEntries(types.data, addedEntries['work-types'])}
      onEntryAdded={(key, entry) => setAddedEntries(current => ({ ...current, [key]: [...current[key], entry] }))}
      onClose={() => setEditor(false)}
      onSave={finishEdit} onDelete={finishDelete} />}
    {invite && <InviteDialog section={section.id} {...invite} onClose={() => setInvite(null)} />}
  </>
}
