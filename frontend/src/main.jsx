import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ChevronRight, Leaf, LogOut, Menu, X } from 'lucide-react'
import { api, Problem, sections } from './shared'
import { Tickets } from './tickets'
import { Directory } from './directory'
import './styles.css'

function Brand() {
  return <span className="brand"><span className="brand-mark"><Leaf size={24} strokeWidth={2} /></span>
    <span>Служба<br />посёлка</span></span>
}

function Login({ onLogin }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    const body = Object.fromEntries(new FormData(event.currentTarget))
    try { onLogin(await api('/login', { method: 'POST', body })) }
    catch (problem) { setError(problem.message) }
    finally { setBusy(false) }
  }
  return <main className="login-page">
    <div className="login-wrap">
      <Brand />
      <form className="login-form edit-form" onSubmit={submit}>
        <h1>Вход в админку</h1>
        <label>Логин<input name="username" autoComplete="username" required /></label>
        <label>Пароль<input name="password" type="password" autoComplete="current-password" required /></label>
        <Problem>{error}</Problem>
        <button className="button primary" disabled={busy}>{busy ? 'Вход…' : 'Войти'}</button>
      </form>
    </div>
  </main>
}

const getSection = () => sections.find(section => '#' + section.id === window.location.hash) || sections[0]

function App() {
  const [user, setUser] = useState(undefined)
  const [section, setSection] = useState(getSection)
  const [menu, setMenu] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  useEffect(() => {
    api('/me').then(setUser, () => setUser(null))
    const navigate = () => { setSection(getSection()); setMenu(false) }
    const expire = () => setUser(null)
    window.addEventListener('hashchange', navigate)
    window.addEventListener('gardener-logout', expire)
    return () => {
      window.removeEventListener('hashchange', navigate)
      window.removeEventListener('gardener-logout', expire)
    }
  }, [])
  async function logout() {
    setLogoutError('')
    try { await api('/logout', { method: 'POST' }); setUser(null) }
    catch (error) { setLogoutError(error.message) }
  }
  if (user === undefined) return <main className="login-page"><p role="status">Загрузка…</p></main>
  if (!user) return <Login onLogin={setUser} />
  return <div className="workspace">
    <a className="skip-link" href="#main" onClick={event => { event.preventDefault(); document.getElementById('main').focus() }}>
      К содержимому
    </a>
    <aside className={'sidebar' + (menu ? ' menu-open' : '')}>
      <a className="brand-link" href="#tickets" onClick={() => setMenu(false)}><Brand /></a>
      <button className="icon-button menu-toggle" aria-expanded={menu} aria-controls="side-nav"
        aria-label={menu ? 'Закрыть меню' : 'Открыть меню'} onClick={() => setMenu(!menu)}>
        {menu ? <X size={22} /> : <Menu size={22} />}
      </button>
      <nav id="side-nav" aria-label="Разделы админки">
        {sections.map(({ id, label, icon: Icon }, index) => <a key={id} href={'#' + id} onClick={() => setMenu(false)}
          className={index === 1 ? 'nav-divider' : ''} aria-current={section.id === id ? 'page' : undefined}>
          <Icon size={19} /> <span>{label}</span>
        </a>)}
      </nav>
      <div className="profile">
        <span className="avatar" aria-hidden="true">{user.username.slice(0, 1).toUpperCase()}</span>
        <span><strong>Администратор</strong><small>{user.username}</small></span>
        <button className="icon-button" aria-label="Выйти" title="Выйти" onClick={logout}><LogOut size={18} /></button>
        <Problem>{logoutError}</Problem>
      </div>
    </aside>
    <div className="main-area">
      <div className="topbar"><span>Управление посёлком</span><ChevronRight size={14} /><strong>{section.label}</strong></div>
      <main id="main" tabIndex={-1} key={section.id} className="main-content">
        {section.id === 'tickets' ? <Tickets /> : <Directory section={section} />}
      </main>
    </div>
  </div>
}

createRoot(document.getElementById('root')).render(<App />)
