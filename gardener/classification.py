import logging
import re
from functools import lru_cache
from math import sqrt

from .config import ROOT

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_CACHE = ROOT / ".models"
MIN_SIMILARITY = 0.60
MIN_MARGIN = 0.075
TOKEN = re.compile(r"[а-яa-z0-9]+")
GENERIC_LABELS = {
    "вид", "работы", "работ", "услуги", "прочее", "общие", "ремонт", "обслуживание",
    "территория", "территории", "дома", "поселка", "и", "в", "на", "для", "по",
}
UNCLEAR_REPORTS = (
    "Что-то сломалось, нужно починить.",
    "Нужна помощь, не знаю к кому обратиться.",
    "У меня есть вопрос по обслуживанию.",
    "Сильный дождь, на улице много луж.",
    "Во дворе громко шумят соседи.",
)

# Each profile pairs common category names with report vocabulary and example descriptions.
PROFILES = (
    (
        ("сантех", "водоснаб", "водопровод", "канализац"),
        ("кран", "смесит", "раковин", "унитаз", "сифон", "засор", "канализац", "водопровод",
         "протеч", "слив", "лопнула труба", "нет воды", "вода не уходит", "слабый напор"),
        ("Из-под раковины течёт, под ней образовалась лужа.",
         "Нажимаю кнопку бачка, а вода не смывается.",
         "Душ еле бежит, невозможно нормально помыться.",
         "Открываю горячую воду, а ничего не идёт.",
         "Из трубы бьёт струя, затапливает пол.",
         "За ночь около туалета на полу появилась вода."),
    ),
    (
        ("электр", "освещен"),
        ("розет", "выключател", "фонар", "ламп", "люстр", "проводк", "провод", "искр", "электр",
         "обесточ", "щиток", "нет света", "выбивает автомат", "не горит свет"),
        ("В доме пропал свет, приборы перестали включаться.",
         "После дождя у входа всё погасло, на дорожке темно.",
         "Нажимаю кнопку на стене, но на лестнице всё равно темно.",
         "Вечером у ворот теперь совсем темно, раньше всё было видно.",
         "При включении чайника выбивает пробки."),
    ),
    (
        ("уборк", "клининг", "мусор", "санитар"),
        ("мусор", "гряз", "отход", "урн", "подмест", "уборк", "пыл", "помой", "сугроб", "снег",
         "вывезти контейнер"),
        ("У входа грязно, нужно подмести площадку.",
         "Баки переполнены, пакеты разбросало по двору.",
         "На крыльце накопились листья, нужно убрать.",
         "На детской площадке валяются бутылки и обёртки.",
         "После снегопада проход занесло, к двери не подойти.",
         "Общий коридор давно не мыли."),
    ),
    (
        ("благоустр", "озелен", "ландшафт"),
        ("ветк", "дерев", "газон", "трав", "куст", "клумб", "подрез", "покос"),
        ("У дорожки после ветра лежат сломанные ветки.",
         "Молодые деревья закрывают проход у детской площадки.",
         "Пора подстричь кусты вдоль дорожки.",
         "Трава на общем участке сильно выросла."),
    ),
    (
        ("отоплен", "теплоснаб"),
        ("батаре", "радиатор", "отоплен", "котел", "котла", "котле", "теплоносител"),
        ("Во всех комнатах стало холодно и обогрев не включается.",
         "Батареи ледяные, температура в доме падает.",
         "Котёл не запускается, дома холодно.",
         "Из радиатора капает вода."),
    ),
    (
        ("ремонт", "строитель", "плотниц"),
        ("ступен", "перил", "двер", "окно", "огражден", "забор", "настил", "плитк", "кровл", "крыш"),
        ("На крыльце шатается ступенька.",
         "Дверь перекосило, теперь её не закрыть.",
         "В ограждении у площадки сломалась секция.",
         "Плитка откололась и лежит на проходе."),
    ),
    (
        ("охран", "доступ", "домофон"),
        ("домофон", "шлагбаум", "пропуск", "калитк", "пульт от ворот"),
        ("Шлагбаум не поднимается по пропуску.",
         "Не получается открыть калитку с брелка.",
         "Домофон не реагирует на вызов."),
    ),
)


def tokens(text):
    return TOKEN.findall(text.casefold().replace("ё", "е"))


def word_starts(words, prefixes):
    return any(word.startswith(prefixes) for word in words)


@lru_cache(maxsize=256)
def profile(name):
    words = tokens(name)
    matched = [group for group in PROFILES if word_starts(words, group[0])]
    cues = tuple(cue for group in matched for cue in group[1])
    labels = set(words) - GENERIC_LABELS
    examples = [example for group in matched for example in group[2]]
    return labels, cues, tuple([name, *examples])


def matches(words, text, name):
    labels, cues, _ = profile(name)
    if labels and labels.issubset(words):
        return True
    return any(
        " " + cue + " " in text if " " in cue else word_starts(words, (cue,))
        for cue in cues
    )


def load_model(*, download=False):
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=MODEL_NAME, cache_dir=str(MODEL_CACHE), threads=2,
                         local_files_only=not download)


@lru_cache(maxsize=1)
def local_model():
    if not MODEL_CACHE.is_dir():
        return None
    try:
        return load_model()
    except Exception as exc:
        logging.getLogger(__name__).warning("Локальная модель распознавания недоступна (%s)", type(exc).__name__)
        return None


def normalized(vector):
    norm = sqrt(float(vector @ vector))
    return vector / norm if norm else vector


@lru_cache(maxsize=256)
def reference_vectors(phrases):
    return tuple(normalized(vector) for vector in local_model().embed(phrases))


def similarity(target, phrases):
    return max(float(target @ reference) for reference in reference_vectors(phrases))


def classify_work(description: str, categories: list[tuple[int, str]]) -> int | None:
    words = tokens(description)
    if not words or not categories:
        return None
    text = " " + " ".join(words) + " "
    unique_words = set(words)
    explicit = [category_id for category_id, name in categories if matches(unique_words, text, name)]
    if explicit:
        return explicit[0] if len(explicit) == 1 else None
    model = local_model()
    if model is None:
        return None
    try:
        target = normalized(next(model.embed([description])))
        ranked = sorted(
            ((similarity(target, profile(name)[2]), category_id) for category_id, name in categories),
            reverse=True,
        )
        unclear_score = similarity(target, UNCLEAR_REPORTS)
    except Exception as exc:
        logging.getLogger(__name__).warning("Не удалось определить вид работ (%s)", type(exc).__name__)
        return None
    score, category_id = ranked[0]
    competing_score = max(unclear_score, ranked[1][0] if len(ranked) > 1 else 0)
    if score < MIN_SIMILARITY or score - competing_score < MIN_MARGIN:
        return None
    return category_id


if __name__ == "__main__":
    load_model(download=True)
