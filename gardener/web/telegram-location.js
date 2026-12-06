const telegram = window.Telegram?.WebApp
const locationManager = telegram?.LocationManager
const draft = new URLSearchParams(window.location.search).get('draft')
const statusText = document.getElementById('status')
const retry = document.getElementById('retry')

function show(text, canRetry = false) {
  statusText.textContent = text
  retry.hidden = !canRetry
}

async function submit(location) {
  try {
    const response = await fetch('/api/telegram/location', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Gardener-Request': '1' },
      body: JSON.stringify({
        init_data: telegram.initData,
        draft,
        latitude: location.latitude,
        longitude: location.longitude,
      }),
    })
    if (response.ok) {
      show('Место добавлено к заявке.')
      telegram.close()
    } else if (response.status === 401 || response.status === 409) {
      const data = await response.json()
      show(data.detail)
    } else {
      show('Не удалось отправить геопозицию. Повторите попытку или напишите место в чате.', true)
    }
  } catch {
    show('Связь прервалась. Повторите попытку или напишите место в чате.', true)
  }
}

function requestLocation() {
  show('Запрашиваем текущую геопозицию…')
  locationManager.getLocation(location => {
    if (location) {
      submit(location)
    } else {
      show('Геопозиция недоступна. Разрешите доступ к ней в Telegram или напишите место в чате.')
    }
  })
}

telegram?.ready()
if (!telegram?.initData || !draft) {
  show('Откройте эту кнопку из заявки в чате с ботом.')
} else if (!locationManager || !telegram.isVersionAtLeast('8.0')) {
  show('На этой версии Telegram напишите место в чате или отправьте точку через меню вложений.')
} else {
  retry.addEventListener('click', requestLocation)
  locationManager.init(() => {
    if (locationManager.isLocationAvailable) {
      requestLocation()
    } else {
      show('На этом устройстве геопозиция недоступна. Напишите место в чате с ботом.')
    }
  })
}
