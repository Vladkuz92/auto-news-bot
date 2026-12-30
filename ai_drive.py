"""«🚗 ТЕСТ-ДРАЙВ від ШІ» — с 31.12.2026 (решение пользователя), через день с обычным «Тест-драйвом» в 15:00.

Рецепт из YouTube-проекта «Автоновости» (файл «Рецепт - Тест-драйв від ШІ для Telegram», 30.12.2026):
ИИ вместо читателя перечитывает как можно больше источников про одну машину с пробегом и отвечает,
стоит ли её брать и какую версию. 5 частей, как у обычного «Тест-драйва», фото из автожурналов со ссылкой.

Работа:
1) машина — по очереди из AI_CARS (без повторов, по кругу);
2) сбор источников (уровень 2, бесплатно): Google News на 10 языках по многим запросам, Википедия на 5 языках,
   база жалоб и отзывных кампаний NHTSA (США), отзывы AUTO.RIA (все страницы), Drive2, CarComplaints,
   комментарии под 10-15 роликами YouTube;
3) Gemini пачками выписывает факты из источников (с номерами источников);
4) Gemini по таблице фактов пишет 5 частей и раскладывает фото.
Число источников и отзывов считает код, не ИИ.
"""

import concurrent.futures as cf
import datetime as dt
import html
import json
import re
import time
from urllib.parse import quote_plus

import requests

# ----------------------------- СПИСОК МАШИН -----------------------------
# id, название в посте, англ. запрос, нем. запрос, укр. запрос, регулярка «это та машина», годы,
# (марка, модель) для NHTSA (только машины, продававшиеся в США; None — нет), (марка, модель) для AUTO.RIA,
# (марка, модель) для Drive2 и CarComplaints.
def _c(cid, name, en, de, uk, rx, y1, y2, nhtsa, ar, d2):
    return {"id": cid, "name": name, "en": en, "de": de, "uk": uk, "rx": re.compile(rx, re.I),
            "years": (y1, y2), "nhtsa": nhtsa, "ar": ar, "d2": d2}


AI_CARS = [
    _c("golf7", "Volkswagen Golf 7", "Volkswagen Golf Mk7", "VW Golf 7", "Volkswagen Golf 7",
       r"golf\s*(7|vii|mk\s?7)\b|mk7 golf", 2012, 2020, ("volkswagen", "golf"), ("volkswagen", "golf"), ("volkswagen", "golf")),
    _c("passatb7", "Volkswagen Passat B7", "Volkswagen Passat B7", "VW Passat B7", "Volkswagen Passat B7",
       r"passat\s*b7|passat.{0,20}(2011|2012|2013|2014)", 2010, 2015, None, ("volkswagen", "passat"), ("volkswagen", "passat")),
    _c("passatb8", "Volkswagen Passat B8", "Volkswagen Passat B8", "VW Passat B8", "Volkswagen Passat B8",
       r"passat\s*b8|passat.{0,20}(2015|2016|2017|2018|2019)", 2014, 2023, None, ("volkswagen", "passat"), ("volkswagen", "passat")),
    _c("jetta6", "Volkswagen Jetta 6", "Volkswagen Jetta Mk6", "VW Jetta 6", "Volkswagen Jetta 6",
       r"jetta\s*(6|vi|mk\s?6)\b|jetta.{0,20}(2011|2012|2013|2014|2015|2016|2017|2018)", 2010, 2018,
       ("volkswagen", "jetta"), ("volkswagen", "jetta"), ("volkswagen", "jetta")),
    _c("tiguan2", "Volkswagen Tiguan 2", "Volkswagen Tiguan Mk2", "VW Tiguan 2", "Volkswagen Tiguan 2",
       r"tiguan\s*(2|ii|mk\s?2|allspace)\b|tiguan.{0,20}(2017|2018|2019|2020|2021|2022|2023)", 2016, 2023,
       ("volkswagen", "tiguan"), ("volkswagen", "tiguan"), ("volkswagen", "tiguan")),
    _c("touareg2", "Volkswagen Touareg 2", "Volkswagen Touareg Mk2", "VW Touareg 2", "Volkswagen Touareg 2",
       r"touareg\s*(2|ii|mk\s?2|7p)\b|touareg.{0,20}(2011|2012|2013|2014|2015|2016|2017)", 2010, 2018,
       ("volkswagen", "touareg"), ("volkswagen", "touareg"), ("volkswagen", "touareg")),
    _c("octavia3", "Skoda Octavia A7", "Skoda Octavia Mk3", "Skoda Octavia 3", "Skoda Octavia A7",
       r"octavia\s*(a7|3|iii|mk\s?3)\b|octavia.{0,20}(2013|2014|2015|2016|2017|2018|2019)", 2012, 2020, None,
       ("skoda", "octavia"), ("skoda", "octavia")),
    _c("superb3", "Skoda Superb 3", "Skoda Superb Mk3", "Skoda Superb 3", "Skoda Superb 3",
       r"superb\s*(3|iii|mk\s?3|b8)\b|superb.{0,20}(2015|2016|2017|2018|2019|2020|2021|2022)", 2015, 2023, None,
       ("skoda", "superb"), ("skoda", "superb")),
    _c("fabia3", "Skoda Fabia 3", "Skoda Fabia Mk3", "Skoda Fabia 3", "Skoda Fabia 3",
       r"fabia\s*(3|iii|mk\s?3)\b|fabia.{0,20}(2015|2016|2017|2018|2019|2020)", 2014, 2021, None,
       ("skoda", "fabia"), ("skoda", "fabia")),
    _c("camry50", "Toyota Camry XV50/55", "Toyota Camry XV50", "Toyota Camry XV50", "Toyota Camry 50",
       r"camry.{0,10}(xv5\d|v5\d|\b5[05]\b)|camry.{0,20}(2012|2013|2014|2015|2016|2017)", 2011, 2017,
       ("toyota", "camry"), ("toyota", "camry"), ("toyota", "camry")),
    _c("camry70", "Toyota Camry XV70", "Toyota Camry XV70", "Toyota Camry XV70", "Toyota Camry 70",
       r"camry.{0,10}(xv70|v70|\b70\b)|camry.{0,20}(2018|2019|2020|2021|2022|2023)", 2017, 2024,
       ("toyota", "camry"), ("toyota", "camry"), ("toyota", "camry")),
    _c("rav4xa40", "Toyota RAV4 XA40", "Toyota RAV4 XA40", "Toyota RAV4 4. Generation", "Toyota RAV4 XA40",
       r"rav\s?4.{0,10}(xa40|4th gen|ca40)|rav\s?4.{0,20}(2013|2014|2015|2016|2017|2018)", 2012, 2018,
       ("toyota", "rav4"), ("toyota", "rav4"), ("toyota", "rav4")),
    _c("corollae180", "Toyota Corolla E180", "Toyota Corolla E180", "Toyota Corolla E18", "Toyota Corolla E180",
       r"corolla.{0,10}(e18\d?|11th gen)|corolla.{0,20}(2013|2014|2015|2016|2017|2018|2019)", 2013, 2019,
       ("toyota", "corolla"), ("toyota", "corolla"), ("toyota", "corolla")),
    _c("prado150", "Toyota Land Cruiser Prado 150", "Toyota Land Cruiser Prado 150", "Toyota Land Cruiser J15",
       "Toyota Land Cruiser Prado 150", r"prado.{0,10}150|land cruiser.{0,10}(j15|150)", 2009, 2023, None,
       ("toyota", "land-cruiser-prado"), ("toyota", "land-cruiser-prado")),
    _c("megane3", "Renault Megane 3", "Renault Megane Mk3", "Renault Megane 3", "Renault Megane 3",
       r"m[eé]gane\s*(3|iii|mk\s?3)\b", 2008, 2016, None, ("renault", "megane"), ("renault", "megane")),
    _c("megane4", "Renault Megane 4", "Renault Megane Mk4", "Renault Megane 4", "Renault Megane 4",
       r"m[eé]gane\s*(4|iv|mk\s?4)\b", 2016, 2023, None, ("renault", "megane"), ("renault", "megane")),
    _c("logan2", "Renault Logan 2", "Dacia Logan Mk2", "Dacia Logan 2", "Renault Logan 2",
       r"logan\s*(2|ii|mk\s?2)\b|logan.{0,20}(2013|2014|2015|2016|2017|2018|2019|2020)", 2012, 2021, None,
       ("renault", "logan"), ("renault", "logan")),
    _c("duster1", "Renault Duster 1", "Dacia Duster Mk1", "Dacia Duster 1", "Renault Duster 1",
       r"duster\s*(1|i|mk\s?1)\b|duster.{0,20}(2010|2011|2012|2013|2014|2015|2016|2017)", 2010, 2018, None,
       ("renault", "duster"), ("renault", "duster")),
    _c("sportageql", "Kia Sportage QL", "Kia Sportage QL", "Kia Sportage QL", "Kia Sportage QL",
       r"sportage.{0,10}(ql|4th gen|\biv\b)|sportage.{0,20}(2016|2017|2018|2019|2020|2021)", 2015, 2021,
       ("kia", "sportage"), ("kia", "sportage"), ("kia", "sportage")),
    _c("ceedjd", "Kia Ceed JD", "Kia Ceed JD", "Kia Ceed JD", "Kia Ceed JD",
       r"c[e']?ee?d.{0,10}(jd|mk\s?2|\bii\b)|cee'd.{0,20}(2012|2013|2014|2015|2016|2017|2018)", 2012, 2018, None,
       ("kia", "ceed"), ("kia", "ceed")),
    _c("tucsontl", "Hyundai Tucson TL", "Hyundai Tucson TL", "Hyundai Tucson TL", "Hyundai Tucson TL",
       r"tucson.{0,10}(tl|3rd gen)|tucson.{0,20}(2016|2017|2018|2019|2020|2021)", 2015, 2021,
       ("hyundai", "tucson"), ("hyundai", "tucson"), ("hyundai", "tucson")),
    _c("elantraad", "Hyundai Elantra AD", "Hyundai Elantra AD", "Hyundai Elantra AD", "Hyundai Elantra AD",
       r"elantra.{0,10}(\bad\b|6th gen)|elantra.{0,20}(2016|2017|2018|2019|2020)", 2015, 2020,
       ("hyundai", "elantra"), ("hyundai", "elantra"), ("hyundai", "elantra")),
    _c("santafedm", "Hyundai Santa Fe DM", "Hyundai Santa Fe DM", "Hyundai Santa Fe DM", "Hyundai Santa Fe DM",
       r"santa fe.{0,10}(\bdm\b|3rd gen)|santa fe.{0,20}(2013|2014|2015|2016|2017|2018)", 2012, 2018,
       ("hyundai", "santa fe"), ("hyundai", "santa-fe"), ("hyundai", "santa-fe")),
    _c("focus3", "Ford Focus 3", "Ford Focus Mk3", "Ford Focus 3", "Ford Focus 3",
       r"focus\s*(3|iii|mk\s?3)\b|focus.{0,20}(2011|2012|2013|2014|2015|2016|2017|2018)", 2010, 2018,
       ("ford", "focus"), ("ford", "focus"), ("ford", "focus")),
    _c("fusion2", "Ford Fusion 2", "Ford Fusion 2013", "Ford Fusion USA", "Ford Fusion",
       r"fusion.{0,20}(2013|2014|2015|2016|2017|2018|2019|2020)|fusion hybrid|fusion energi", 2012, 2020,
       ("ford", "fusion"), ("ford", "fusion"), ("ford", "fusion")),
    _c("escape3", "Ford Escape 3", "Ford Escape 2013", "Ford Kuga 2", "Ford Escape",
       r"(escape|kuga).{0,20}(2013|2014|2015|2016|2017|2018|2019)|kuga\s*(2|ii|mk\s?2)\b", 2012, 2019,
       ("ford", "escape"), ("ford", "escape"), ("ford", "escape")),
    _c("mondeo4", "Ford Mondeo 4", "Ford Mondeo Mk4", "Ford Mondeo 4", "Ford Mondeo 4",
       r"mondeo\s*(4|iv|mk\s?4)\b|mondeo.{0,20}(2008|2009|2010|2011|2012|2013|2014)", 2007, 2014, None,
       ("ford", "mondeo"), ("ford", "mondeo")),
    _c("roguet32", "Nissan Rogue T32", "Nissan Rogue 2014", "Nissan X-Trail T32", "Nissan Rogue",
       r"(rogue|x-?trail).{0,20}(t32|2014|2015|2016|2017|2018|2019|2020)", 2013, 2020,
       ("nissan", "rogue"), ("nissan", "rogue"), ("nissan", "rogue")),
    _c("qashqaij11", "Nissan Qashqai J11", "Nissan Qashqai J11", "Nissan Qashqai J11", "Nissan Qashqai J11",
       r"qashqai.{0,10}(j11|mk\s?2|\bii\b)|qashqai.{0,20}(2014|2015|2016|2017|2018|2019|2020)|rogue sport", 2013, 2021,
       ("nissan", "rogue sport"), ("nissan", "qashqai"), ("nissan", "qashqai")),
    _c("leaf1", "Nissan Leaf ZE0/AZE0", "Nissan Leaf first generation", "Nissan Leaf erste Generation", "Nissan Leaf",
       r"leaf.{0,20}(ze0|aze0|first gen|2011|2012|2013|2014|2015|2016|2017|24\s?kwh|30\s?kwh)", 2010, 2017,
       ("nissan", "leaf"), ("nissan", "leaf"), ("nissan", "leaf")),
    _c("leaf2", "Nissan Leaf ZE1", "Nissan Leaf second generation", "Nissan Leaf zweite Generation", "Nissan Leaf ZE1",
       r"leaf.{0,20}(ze1|second gen|2018|2019|2020|2021|2022|2023|40\s?kwh|62\s?kwh|e\+)", 2017, 2024,
       ("nissan", "leaf"), ("nissan", "leaf"), ("nissan", "leaf")),
    _c("mazda6gj", "Mazda 6 GJ", "Mazda6 GJ", "Mazda 6 GJ", "Mazda 6 GJ",
       r"mazda\s?6.{0,10}(gj|gl|3rd gen)|mazda\s?6.{0,20}(2013|2014|2015|2016|2017|2018|2019|2020|2021)", 2012, 2022,
       ("mazda", "mazda6"), ("mazda", "6"), ("mazda", "6")),
    _c("cx5ke", "Mazda CX-5 KE", "Mazda CX-5 first generation", "Mazda CX-5 KE", "Mazda CX-5 KE",
       r"cx-?5.{0,10}(\bke\b|first gen|mk\s?1)|cx-?5.{0,20}(2012|2013|2014|2015|2016)", 2012, 2017,
       ("mazda", "cx-5"), ("mazda", "cx-5"), ("mazda", "cx-5")),
    _c("mazda3bm", "Mazda 3 BM", "Mazda3 BM", "Mazda 3 BM", "Mazda 3 BM",
       r"mazda\s?3.{0,10}(\bbm\b|\bbn\b|3rd gen)|mazda\s?3.{0,20}(2014|2015|2016|2017|2018)", 2013, 2018,
       ("mazda", "mazda3"), ("mazda", "3"), ("mazda", "3")),
    _c("accord9", "Honda Accord 9", "Honda Accord 9th generation", "Honda Accord 9", "Honda Accord 9",
       r"accord\s*(9|ix|9th gen)\b|accord.{0,20}(2013|2014|2015|2016|2017)", 2012, 2017,
       ("honda", "accord"), ("honda", "accord"), ("honda", "accord")),
    _c("crv4", "Honda CR-V 4", "Honda CR-V 4th generation", "Honda CR-V 4", "Honda CR-V 4",
       r"cr-?v\s*(4|iv|4th gen)\b|cr-?v.{0,20}(2012|2013|2014|2015|2016)", 2011, 2016,
       ("honda", "cr-v"), ("honda", "cr-v"), ("honda", "cr-v")),
    _c("outlander3", "Mitsubishi Outlander 3", "Mitsubishi Outlander 3rd generation", "Mitsubishi Outlander 3",
       "Mitsubishi Outlander 3", r"outlander\s*(3|iii|phev)\b|outlander.{0,20}(2013|2014|2015|2016|2017|2018|2019|2020)",
       2012, 2021, ("mitsubishi", "outlander"), ("mitsubishi", "outlander"), ("mitsubishi", "outlander")),
    _c("lancerx", "Mitsubishi Lancer X", "Mitsubishi Lancer 2008", "Mitsubishi Lancer 10", "Mitsubishi Lancer X",
       r"lancer\s*(x|10)\b|lancer.{0,20}(2008|2009|2010|2011|2012|2013|2014|2015|2016|2017)", 2007, 2017,
       ("mitsubishi", "lancer"), ("mitsubishi", "lancer"), ("mitsubishi", "lancer")),
    _c("bmw3f30", "BMW 3 Series F30", "BMW 3 Series F30", "BMW 3er F30", "BMW 3 F30",
       r"\bf3[014]\b|3 series.{0,20}(2012|2013|2014|2015|2016|2017|2018)|3er.{0,10}f30", 2011, 2019, None,
       ("bmw", "3-series"), ("bmw", "3-series")),
    _c("bmw5f10", "BMW 5 Series F10", "BMW 5 Series F10", "BMW 5er F10", "BMW 5 F10",
       r"\bf1[01]\b|5 series.{0,20}(2010|2011|2012|2013|2014|2015|2016)|5er.{0,10}f10", 2009, 2017, None,
       ("bmw", "5-series"), ("bmw", "5-series")),
    _c("bmwx5f15", "BMW X5 F15", "BMW X5 F15", "BMW X5 F15", "BMW X5 F15",
       r"x5.{0,10}f15|x5.{0,20}(2014|2015|2016|2017|2018)", 2013, 2018, None, ("bmw", "x5"), ("bmw", "x5")),
    _c("audia4b8", "Audi A4 B8", "Audi A4 B8", "Audi A4 B8", "Audi A4 B8",
       r"a4.{0,10}b8|a4.{0,20}(2008|2009|2010|2011|2012|2013|2014|2015)", 2007, 2015,
       ("audi", "a4"), ("audi", "a4"), ("audi", "a4")),
    _c("audia6c7", "Audi A6 C7", "Audi A6 C7", "Audi A6 C7", "Audi A6 C7",
       r"a6.{0,10}c7|a6.{0,20}(2011|2012|2013|2014|2015|2016|2017|2018)", 2011, 2018,
       ("audi", "a6"), ("audi", "a6"), ("audi", "a6")),
    _c("audiq58r", "Audi Q5 8R", "Audi Q5 first generation", "Audi Q5 8R", "Audi Q5 8R",
       r"q5.{0,10}(8r|first gen|mk\s?1)|q5.{0,20}(2009|2010|2011|2012|2013|2014|2015|2016|2017)", 2008, 2017,
       ("audi", "q5"), ("audi", "q5"), ("audi", "q5")),
    _c("w204", "Mercedes C-Class W204", "Mercedes C-Class W204", "Mercedes C-Klasse W204", "Mercedes C W204",
       r"w20[34]|c-?class.{0,20}(2008|2009|2010|2011|2012|2013|2014)|c-?klasse.{0,10}w204", 2007, 2014, None,
       ("mercedes-benz", "c-class"), ("mercedes", "c-class")),
    _c("w205", "Mercedes C-Class W205", "Mercedes C-Class W205", "Mercedes C-Klasse W205", "Mercedes C W205",
       r"w205|c-?class.{0,20}(2015|2016|2017|2018|2019|2020|2021)|c-?klasse.{0,10}w205", 2014, 2021, None,
       ("mercedes-benz", "c-class"), ("mercedes", "c-class")),
    _c("w212", "Mercedes E-Class W212", "Mercedes E-Class W212", "Mercedes E-Klasse W212", "Mercedes E W212",
       r"w212|e-?class.{0,20}(2010|2011|2012|2013|2014|2015|2016)|e-?klasse.{0,10}w212", 2009, 2016, None,
       ("mercedes-benz", "e-class"), ("mercedes", "e-class")),
    _c("model3", "Tesla Model 3", "Tesla Model 3 used", "Tesla Model 3 gebraucht", "Tesla Model 3",
       r"model\s?3", 2017, 2023, ("tesla", "model 3"), ("tesla", "model-3"), ("tesla", "model-3")),
    _c("models", "Tesla Model S", "Tesla Model S used", "Tesla Model S gebraucht", "Tesla Model S",
       r"model\s?s\b", 2012, 2021, ("tesla", "model s"), ("tesla", "model-s"), ("tesla", "model-s")),
    _c("astraj", "Opel Astra J", "Vauxhall Astra J", "Opel Astra J", "Opel Astra J",
       r"astra\s*(j|mk\s?6|iv)\b|astra.{0,20}(2010|2011|2012|2013|2014|2015)", 2009, 2015, None,
       ("opel", "astra"), ("opel", "astra")),
    _c("peugeot308t9", "Peugeot 308 T9", "Peugeot 308 Mk2", "Peugeot 308 T9", "Peugeot 308 T9",
       r"308.{0,10}(t9|mk\s?2|\bii\b)|308.{0,20}(2014|2015|2016|2017|2018|2019|2020)", 2013, 2021, None,
       ("peugeot", "308"), ("peugeot", "308")),
    _c("foresterSJ", "Subaru Forester SJ", "Subaru Forester SJ", "Subaru Forester SJ", "Subaru Forester SJ",
       r"forester.{0,10}(\bsj\b|4th gen)|forester.{0,20}(2013|2014|2015|2016|2017|2018)", 2012, 2018,
       ("subaru", "forester"), ("subaru", "forester"), ("subaru", "forester")),
]

# ----------------------------- НАСТРОЙКИ -----------------------------
AI_MARK = "🚗"
AI_TITLE = "ТЕСТ-ДРАЙВ від ШІ"
MAX_ARTICLES = 100          # сколько статей бот пробует открыть
ARTICLE_TEXT = 5000         # символов текста статьи для ИИ
BATCH_CHARS = 60_000        # символов на один запрос «выписать факты» (≈15 000 токенов)
MAX_BATCHES = 6             # не больше 6 запросов «выписать факты» (лимит Gemini: ~60 в день на проект)
MIN_SOURCES = 6             # меньше — серия не выходит (вместо неё обычный «Тест-драйв»)
AI_PHOTOS_CANDIDATES = 14
UA_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0 Safari/537.36", "Accept-Language": "en,uk;q=0.9,de;q=0.8"}

# Google News: (язык, регион) и запросы на этом языке. {en}/{de}/{uk} — названия машины.
GN_REGIONS = {
    "en-GB": "hl=en-GB&gl=GB&ceid=GB:en", "en-US": "hl=en-US&gl=US&ceid=US:en", "de": "hl=de&gl=DE&ceid=DE:de",
    "uk": "hl=uk&gl=UA&ceid=UA:uk", "pl": "hl=pl&gl=PL&ceid=PL:pl", "cs": "hl=cs&gl=CZ&ceid=CZ:cs",
    "fr": "hl=fr&gl=FR&ceid=FR:fr", "it": "hl=it&gl=IT&ceid=IT:it", "es": "hl=es&gl=ES&ceid=ES:es",
    "lt": "hl=lt&gl=LT&ceid=LT:lt", "nl": "hl=nl&gl=NL&ceid=NL:nl",
}
GN_QUERIES = [
    ("en-GB", "{en} used buying guide"), ("en-GB", "{en} used review"), ("en-GB", "{en} common problems"),
    ("en-GB", "{en} reliability"), ("en-US", "{en} problems"), ("en-US", "{en} used buyers guide"),
    ("en-US", "{en} recall"), ("en-GB", "{en} what to look for"),
    ("de", "{de} Gebrauchtwagen"), ("de", "{de} Mängel"), ("de", "{de} TÜV"), ("de", "{de} Schwachstellen"),
    ("uk", "{uk} вживаний"), ("uk", "{uk} відгуки"), ("uk", "{uk} проблеми"), ("uk", "{uk} огляд"),
    ("pl", "{de} używany"), ("pl", "{de} usterki"), ("cs", "{de} ojetina"), ("cs", "{de} zkušenosti"),
    ("fr", "{de} occasion fiabilité"), ("it", "{de} usata difetti"), ("es", "{de} segunda mano problemas"),
    ("lt", "{de} naudotas"), ("nl", "{de} occasion problemen"),
]
WIKI_LANGS = ["en", "de", "uk", "pl", "fr"]
BAD_SITES = re.compile(r"(\.ru/|\.ru$|\.by/|drom\.|youtube\.com|facebook\.com|instagram\.com|tiktok\.com|"
                       r"ebay\.|autoscout24\.[a-z]+/(lst|angebote)|mobile\.de/(fahrzeuge|auto)|olx\.|cars\.com/shopping)", re.I)


def gnews_url(query, region):
    return f"https://news.google.com/rss/search?q={quote_plus(query)}&{GN_REGIONS[region]}"


def _get(url, timeout=20, **kw):
    return requests.get(url, headers=kw.pop("headers", UA_HEADERS), timeout=timeout, **kw)


def _strip(page):
    page = re.sub(r"(?is)<(script|style|noscript|nav|header|footer|aside|form|svg)[^>]*>.*?</\1>", " ", page)
    page = html.unescape(re.sub(r"<[^>]+>", "\n", page))
    return "\n".join(l.strip() for l in page.splitlines() if len(l.strip()) > 1)


# ----------------------------- СБОР ИСТОЧНИКОВ -----------------------------

def gather_news(B, car):
    """Google News на 11 языках: кандидаты-статьи (заголовок, ссылка, источник), только про эту машину."""
    import feedparser
    found, seen = [], set()
    names = {"en": car["en"], "de": car["de"], "uk": car["uk"]}

    def one(q):
        region, tmpl = q
        query = tmpl.format(**names)
        try:
            feed = feedparser.parse(_get(gnews_url(query, region)).content)
            return [(e.get("title", ""), e.get("link", ""), (e.get("source") or {}).get("title", "")) for e in feed.entries]
        except Exception as e:
            print(f"[!] Google News «{query}»: {e}")
            return []

    with cf.ThreadPoolExecutor(6) as ex:
        results = list(ex.map(one, GN_QUERIES))
    total = 0
    for (region, tmpl), entries in zip(GN_QUERIES, results):
        total += len(entries)
        for title, link, src in entries:
            t = re.sub(r"\s+-\s+[^-]+$", "", title)
            key = re.sub(r"\W+", " ", t.lower()).strip()[:80]
            if key in seen or not car["rx"].search(title):
                continue
            seen.add(key)
            found.append({"title": t, "link": link, "source": src or "Google News", "lang": region})
    print(f"[ok] Google News: {len(GN_QUERIES)} запросов, {total} результатов, про эту машину: {len(found)}")
    return found


def open_articles(B, cands, car):
    """Открывает статьи параллельно: раскрывает ссылки Google News, читает текст и картинки."""
    def one(c):
        link = B.resolve_google_link(c["link"])
        if "news.google.com" in link or BAD_SITES.search(link):
            return None
        text, images = B.load_article(link)
        if len(text) < 700 or not car["rx"].search(text + " " + c["title"]):
            return None
        site = re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*$", r"\1", link))
        return {"kind": "article", "title": c["title"], "url": link, "site": site, "source": c["source"],
                "text": text[:ARTICLE_TEXT], "images": images, "lang": c["lang"]}

    docs, seen_urls = [], set()
    with cf.ThreadPoolExecutor(8) as ex:
        for d in ex.map(one, cands[:MAX_ARTICLES]):
            if d and B.normalize_link(d["url"]) not in seen_urls:
                seen_urls.add(B.normalize_link(d["url"]))
                docs.append(d)
    print(f"[ok] Статей открыто и прочитано: {len(docs)} из {min(len(cands), MAX_ARTICLES)} "
          f"({len({d['site'] for d in docs})} разных сайтов)")
    return docs


def gather_wiki(car):
    docs = []
    for lang in WIKI_LANGS:
        q = car["en"] if lang in ("en", "fr") else (car["uk"] if lang == "uk" else car["de"])
        try:
            api = f"https://{lang}.wikipedia.org/w/api.php"
            s = _get(api, params={"action": "query", "list": "search", "srsearch": q, "format": "json", "srlimit": 3},
                     headers={"User-Agent": "AutoNewsBot/1.0 (Telegram @CarlifeAvtonov)"}).json()
            hits = [h["title"] for h in s.get("query", {}).get("search", []) if car["rx"].search(h["title"])
                    or any(w.lower() in h["title"].lower() for w in car["en"].split()[1:2])]
            if not hits:
                continue
            title = hits[0]
            p = _get(api, params={"action": "query", "prop": "extracts", "explaintext": 1, "titles": title,
                                  "format": "json", "redirects": 1},
                     headers={"User-Agent": "AutoNewsBot/1.0 (Telegram @CarlifeAvtonov)"}).json()
            text = next(iter(p["query"]["pages"].values())).get("extract", "")
            if len(text) > 500:
                docs.append({"kind": "wiki", "title": f"Wikipedia ({lang}): {title}", "site": f"{lang}.wikipedia.org",
                             "url": f"https://{lang}.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                             "text": text[:8000]})
        except Exception as e:
            print(f"[!] Википедия {lang}: {e}")
    print(f"[ok] Википедия: {len(docs)} статей ({', '.join(d['site'].split('.')[0] for d in docs)})")
    return docs


def gather_nhtsa(car):
    """Американская база NHTSA: жалобы владельцев и отзывные кампании по годам (бесплатно, без ключа)."""
    if not car["nhtsa"]:
        return [], 0
    make, model = car["nhtsa"]
    y1, y2 = car["years"]
    complaints, recalls, comps = [], [], {}
    for year in range(max(y1, 2010), y2 + 1):
        try:
            c = _get("https://api.nhtsa.gov/complaints/complaintsByVehicle",
                     params={"make": make, "model": model, "modelYear": year}).json()
            for r in c.get("results", []):
                complaints.append((year, r.get("components", ""), (r.get("summary") or "")[:300]))
                for comp in str(r.get("components", "")).split(","):
                    comps[comp.strip()] = comps.get(comp.strip(), 0) + 1
            rc = _get("https://api.nhtsa.gov/recalls/recallsByVehicle",
                      params={"make": make, "model": model, "modelYear": year}).json()
            for r in rc.get("results", []):
                recalls.append((year, r.get("Component", ""), (r.get("Summary") or "")[:300]))
        except Exception as e:
            print(f"[!] NHTSA {year}: {e}")
    if not complaints and not recalls:
        print("[ok] NHTSA: данных нет")
        return [], 0
    top = sorted(comps.items(), key=lambda x: -x[1])[:12]
    uniq_recalls = list({r[2][:120]: r for r in recalls}.values())
    text = (f"База NHTSA (США), {make} {model} {max(y1, 2010)}-{y2}: {len(complaints)} скарг власників, "
            f"{len(uniq_recalls)} відкличних кампаній.\nНайчастіші вузли у скаргах: "
            + "; ".join(f"{k} - {v}" for k, v in top)
            + "\n\nВідкличні кампанії:\n" + "\n".join(f"- {y}: {c}: {s}" for y, c, s in uniq_recalls[:25])
            + "\n\nПриклади скарг:\n" + "\n".join(f"- {y}: {c}: {s}" for y, c, s in complaints[:60]))
    print(f"[ok] NHTSA: {len(complaints)} жалоб, {len(uniq_recalls)} отзывных кампаний")
    return [{"kind": "db", "title": "NHTSA: скарги та відкличні кампанії (США)", "site": "nhtsa.gov",
             "url": f"https://www.nhtsa.gov/vehicle/{y2}/{make}/{quote_plus(model)}", "text": text[:14000]}], len(complaints)


def gather_autoria(car):
    """Отзывы AUTO.RIA — все страницы (до 15), только нужные годы, + средняя цена."""
    brand, model = car["ar"]
    base = f"https://auto.ria.com/uk/reviews/{brand}/{model}/"
    y1, y2 = car["years"]
    texts, total, price, pages = [], None, "", 0
    seen = set()
    for page in range(1, 16):
        url = base if page == 1 else f"{base}?page={page}"
        try:
            r = _get(url)
        except Exception as e:
            print(f"[!] AUTO.RIA: {e}")
            break
        if r.status_code != 200:
            break
        text = _strip(r.text)
        if page == 1:
            m = re.search(r"Знайдено\s+([\d\s]+)\s+відгук", text)
            total = int(re.sub(r"\D", "", m.group(1))) if m else 0
            pm = re.search(r"Середня ціна[^\n]*\n?[^\n]*?(\$?\s?[\d\s]{3,}\s?\$?)", text)
            price = pm.group(0).replace("\n", " ")[:120] if pm else ""
        # отзывы: блоки с годом выпуска; берём абзацы, где упомянут год из нужного диапазона
        blocks = re.split(r"\n(?=[^\n]{0,80}\b(?:19|20)\d\d\b[^\n]{0,40}\n)", text)
        new = 0
        for b in blocks:
            years = [int(y) for y in re.findall(r"\b(20[0-2]\d)\b", b[:200])]
            if not years or not any(y1 <= y <= y2 for y in years):
                continue
            k = b[:150]
            if k in seen or len(b) < 150:
                continue
            seen.add(k)
            texts.append(b[:900])
            new += 1
        pages = page
        if new == 0 and page > 1:
            break
    if not texts:
        print(f"[ok] AUTO.RIA: {base} — отзывов на эти годы нет (всего {total})")
        return [], 0
    text = (f"Відгуки власників на AUTO.RIA ({base}): всього {total} відгуків на модель, з них про {y1}-{y2} роки "
            f"прочитано {len(texts)}. {price}\n\n" + "\n---\n".join(texts))
    print(f"[ok] AUTO.RIA: {len(texts)} отзывов на {y1}-{y2} годы ({pages} стр., всего на модель {total}); {price[:60]}")
    return [{"kind": "reviews", "title": "AUTO.RIA: відгуки власників", "site": "auto.ria.com", "url": base,
             "text": text[:20000]}], len(texts)


def gather_drive2(car):
    """Drive2 (решение пользователя 30.12.2026): бортжурналы владельцев. Открытые страницы модели."""
    brand, model = car["d2"]
    docs, n = [], 0
    for url in (f"https://www.drive2.ru/cars/{brand}/{model}/", f"https://www.drive2.com/cars/{brand}/{model}/"):
        try:
            r = _get(url)
            print(f"[..] Drive2: {url} — {r.status_code}, {len(r.text)} байт")
            if r.status_code != 200:
                continue
            # ссылки на записи бортжурналов
            links = list(dict.fromkeys(re.findall(r'href="(/l/\d+/?)"', r.text)))[:25]
            entries = []
            def one(l):
                try:
                    p = _get("https://www.drive2.ru" + l)
                    if p.status_code != 200:
                        return ""
                    t = _strip(p.text)
                    return t[:1500]
                except Exception:
                    return ""
            with cf.ThreadPoolExecutor(6) as ex:
                entries = [e for e in ex.map(one, links) if len(e) > 300]
            if entries:
                n = len(entries)
                docs.append({"kind": "reviews", "title": "Drive2: бортжурнали власників", "site": "drive2.ru", "url": url,
                             "text": ("Записи з бортжурналів власників на Drive2:\n\n" + "\n---\n".join(entries))[:20000]})
                break
            print(f"[..] Drive2: записей бортжурналов не найдено (ссылок {len(links)})")
        except Exception as e:
            print(f"[!] Drive2: {e}")
    print(f"[ok] Drive2: {n} записей")
    return docs, n


def gather_carcomplaints(car):
    brand, model = car["d2"]
    url = f"https://www.carcomplaints.com/{brand.title().replace('-', '_')}/{model.title().replace('-', '_')}/"
    try:
        r = _get(url)
        print(f"[..] CarComplaints: {url} — {r.status_code}")
        if r.status_code != 200:
            return []
        text = _strip(r.text)
        y1, y2 = car["years"]
        lines = [l for l in text.splitlines() if re.search(r"\b(20[0-2]\d)\b", l) or "complaint" in l.lower()
                 or "problem" in l.lower()]
        body = "\n".join(lines)[:6000]
        if len(body) < 300:
            return []
        return [{"kind": "db", "title": "CarComplaints: статистика скарг по роках (США)", "site": "carcomplaints.com",
                 "url": url, "text": body}]
    except Exception as e:
        print(f"[!] CarComplaints: {e}")
        return []


def gather_youtube(B, car):
    """Комментарии под 10-15 роликами (обзоры б/у, отзывы владельцев) на англ., нем. и укр."""
    if not B.YOUTUBE_KEY:
        return [], 0
    queries = [(f"{car['en']} buying used problems", "en"), (f"{car['en']} owner review", "en"),
               (f"{car['de']} Gebrauchtwagen", "de"), (f"{car['uk']} відгук власника", "uk")]
    vids, seen = [], set()
    for q, lang in queries:
        try:
            res = B._yt("search", part="snippet", q=q, type="video", maxResults=8, order="relevance",
                        relevanceLanguage=lang)
            for it in res.get("items", []):
                title = html.unescape(it["snippet"]["title"])
                if it["id"]["videoId"] not in seen and car["rx"].search(title + " " + it["snippet"].get("description", "")):
                    seen.add(it["id"]["videoId"])
                    vids.append((it["id"]["videoId"], title))
        except Exception as e:
            print(f"[!] YouTube «{q}»: {e}")
    vids = vids[:15]
    lines, n = [], 0
    for vid, title in vids:
        try:
            th = B._yt("commentThreads", part="snippet", videoId=vid, maxResults=60, order="relevance",
                       textFormat="plainText")
        except Exception:
            continue
        cm = []
        for c in th.get("items", []):
            top = c["snippet"]["topLevelComment"]["snippet"]
            t = B.clean_text(top.get("textDisplay", ""), 350)
            if len(t) >= 50:
                cm.append((top.get("likeCount", 0), t))
        cm.sort(reverse=True)
        if cm:
            lines.append(f"Під відео «{title}»:")
            lines += [f"  - ({k} лайків) {t}" for k, t in cm[:15]]
            n += len(cm[:15])
    print(f"[ok] YouTube: {len(vids)} роликов, {n} комментариев")
    if not lines:
        return [], 0
    return [{"kind": "reviews", "title": f"Коментарі YouTube ({len(vids)} відео)", "site": "youtube.com",
             "url": "https://www.youtube.com/results?search_query=" + quote_plus(car["en"]),
             "text": "\n".join(lines)[:20000]}], n


def gather_all(B, car):
    t0 = time.time()
    print(f"\n===== СБОР ИСТОЧНИКОВ: {car['name']} ({car['years'][0]}-{car['years'][1]}) =====")
    cands = gather_news(B, car)
    docs = open_articles(B, cands, car)
    docs += gather_wiki(car)
    reviews = 0
    for fn in (gather_nhtsa, gather_autoria, gather_drive2):
        d, n = fn(car)
        docs += d
        reviews += n
    docs += gather_carcomplaints(car)
    d, n = gather_youtube(B, car)
    docs += d
    reviews += n
    for i, d in enumerate(docs):
        d["id"] = i + 1
    sites = {d["site"] for d in docs}
    print(f"[ok] ИТОГО: {len(docs)} источников ({len(sites)} разных сайтов), отзывов и жалоб владельцев: {reviews}; "
          f"{int(time.time() - t0)} с")
    return docs, reviews


# ----------------------------- ИИ: ФАКТЫ И ТЕКСТ -----------------------------

FACTS_TASK = """Ти — ретельний редактор-дослідник. Нижче пронумеровані джерела про {name} ({y1}-{y2}).
Випиши з них УСІ корисні для покупця вживаного авто факти: що хвалять, типові поломки (обов'язково — до якого мотора,
коробки, років належить), ціни ремонту, ціни на ринку, відкличні кампанії, статистика надійності (TÜV, ADAC, NHTSA тощо),
витрата, що перевірити при огляді, які версії кращі. Кожен факт — окремо, коротко, своїми словами, з цифрами.
Вказуй номери джерел, де факт є. Не вигадуй, не узагальнюй те, чого немає в тексті. Факти не про це покоління
(інші роки, інша модель) - пропускай. Думки окремих людей позначай kind="opinion".

Поверни ТІЛЬКИ JSON:
{{"facts": [{{"fact": "<факт українською>", "applies": "<мотор/коробка/роки або 'усі'>",
  "kind": "praise|problem|repair_cost|price|recall|stats|check|version|consumption|opinion",
  "sources": [<номери джерел>]}}]}}

ДЖЕРЕЛА:
{docs}"""

AI_WRITE_TASK = """Ти пишеш рубрику «Тест-драйв від ШІ» для українського Telegram-каналу про авто. Мова — {lang}.
КОНЦЕПЦІЯ: в еру ШІ тест-драйв виглядає так: ШІ замість людини перечитав інтернет про машину і видає це соковито й стисло.
Автор (ШІ) каже, що він замість читача переглянув інтернет: «Поки ти спав, я перечитав…» - з ТОЧНИМИ числами:
{n_sources} джерел і {n_reviews} відгуків і скарг власників (ці числа порахував код, пиши саме їх). Ніколи не пиши, що ми
їздили на машині («за кермом я не сидів» - можна з жартом). Головне питання: чи варто купувати {name} з пробігом і яку версію.

МАНЕРА: жива мова в дусі відомого британського автоведучого (різка особиста думка, абсурдні порівняння з серйозним обличчям,
похвала з підступом) - тільки манера, без його імені, фірмових фраз і цитат. До читача на «ти». Не як текст від ChatGPT,
мінімум канцеляриту. Без кума, дядька, сусіда та інших «знайомих». Перебільшення - тільки в жартах; цифри, поломки і ціни -
точні, з таблиці фактів. Важливу пораду - прямо, без жарту. 4-6 жартів на весь текст. Смієшся з машин, не з людей.
УНИКАЙ: питання і одразу відповідь собі (максимум один раз); «це не X, це Y»; переліки рівно по три і рубані фрази підряд;
красивий афоризм у кінці кожного абзацу; штампи «варто зазначити», «даний автомобіль», «низка переваг», «у сьогоднішньому огляді».
Початок і порівняння - нові, не як у минулих випусках:
{previous}

ПРАВИЛА ФАКТІВ: бери факти ТІЛЬКИ з таблиці нижче. Факт, який підтверджують 2+ незалежні джерела - стверджуй.
Факт з одного джерела - «власники скаржаться», «один власник пише», «за даними <джерело>». Джерела суперечать - назви обидві версії.
Поломку прив'язуй до мотора/коробки/років. Ціни - з роком і країною (за замовчуванням ринок України, кілометри; долари або гривні).
Немає даних - не вигадуй, пиши коротше. Без порад щодо кредитів, страховки, юридичних питань.

СТРУКТУРА - РІВНО 5 частин (кожна 350-700 символів, ліміт Telegram 1024 разом із заголовком):
1. "section": "Знайомство" - гачок (1-2 фрази про характер машини), прийом «поки ти спав, я перечитав {n_sources} джерел і
   {n_reviews} відгуків…», за що хвалять (1-2 цифри).
2. "section": "Де болить" - головна проблема простими словами: у яких версій, скільки коштує ремонт.
3. "section": "Ще перевір" - 3-5 пунктів списком через «- » (дрібніші проблеми).
4. "section": "Яку брати" - яку версію брати і чого уникати; ціни з роком і країною.
5. "section": "Вердикт" - що зробити на огляді (коротко), вердикт, у кінці - одне питання читачам.
"headline": «<коротка назва моделі>: тест-драйв від ШІ».

ФОТО: нижче {n} фото (Фото 0 ... Фото {last}) з автожурналів, з іменами файлів. Розклади по частинах: частина 1 - 1 фото,
2 - до 3, 3 - до 2, 4 - до 3, 5 - 1; кожне фото один раз; разом до 10. Бери ТІЛЬКИ фото саме цього покоління ({y1}-{y2}):
інше покоління, інша модель, логотипи, люди, деталі не тієї машини - не бери (дивись на фото і на ім'я файлу). Нема підходящих - [].

ТАБЛИЦЯ ФАКТІВ (номери джерел у дужках; список джерел - нижче):
{facts}

ДЖЕРЕЛА: {sources}

Поверни ТІЛЬКИ JSON:
{{"model": "<коротка назва, напр. Golf 7>", "headline": "<...: тест-драйв від ШІ>",
  "parts": [{{"section": "Знайомство", "text": "<текст>", "photos": [<номери фото>]}}, ...5 частин],
  "used_facts": [{{"fact": "<факт, використаний у тексті>", "sources": [<номери>]}}],
  "hashtags": ["#Volkswagen", "#Golf", "#UsedCars"]}}"""


def extract_facts(B, car, docs):
    """Пачками по BATCH_CHARS символов: ИИ выписывает факты с номерами источников."""
    batches, cur, size = [], [], 0
    for d in docs:
        block = f"[{d['id']}] {d['title']} ({d['site']})\n{d['text']}\n"
        if cur and size + len(block) > BATCH_CHARS:
            batches.append(cur)
            cur, size = [], 0
        cur.append(block)
        size += len(block)
    if cur:
        batches.append(cur)
    if len(batches) > MAX_BATCHES:  # слишком много — ужимаем: длинные тексты короче
        print(f"[..] Пачек {len(batches)} > {MAX_BATCHES} — укорачиваю тексты")
        for d in docs:
            d["text"] = d["text"][:int(len(d["text"]) * MAX_BATCHES / len(batches))]
        return extract_facts(B, car, docs)
    facts = []
    for k, batch in enumerate(batches, 1):
        prompt = FACTS_TASK.format(name=car["name"], y1=car["years"][0], y2=car["years"][1], docs="\n".join(batch))
        try:
            res = B.ask_gemini(prompt, "facts")
            got = [f for f in res.get("facts") or [] if isinstance(f, dict) and f.get("fact")]
            facts += got
            print(f"[ok] Факты, пачка {k}/{len(batches)}: {len(got)}")
        except Exception as e:
            print(f"[!] Пачка {k}/{len(batches)} не обработана: {e}")
    return facts


def facts_table(facts):
    lines = []
    order = ["praise", "stats", "problem", "repair_cost", "recall", "check", "consumption", "version", "price", "opinion"]
    for kind in order + ["other"]:
        group = [f for f in facts if (f.get("kind") if f.get("kind") in order else "other") == kind]
        for f in group:
            src = sorted({s for s in f.get("sources") or [] if isinstance(s, int)})
            lines.append(f"- [{kind}] {f['fact']} | {f.get('applies', '')} | джерела: {src}")
    return "\n".join(lines)


def run(B, state, slot, car_id=None):
    """Серия «Тест-драйв від ШІ». True — опубликовано (или показано в пробном запуске)."""
    done = state.setdefault("ai_drive_done", [])
    if car_id:
        car = next((c for c in AI_CARS if c["id"] == car_id or c["name"].lower() == car_id.lower()), None)
        if not car:
            raise ValueError(f"машины «{car_id}» нет в списке AI_CARS")
    else:
        rest = [c for c in AI_CARS if c["id"] not in done]
        if not rest:
            done.clear()
            rest = list(AI_CARS)
        car = rest[0]
    docs, n_reviews = gather_all(B, car)
    if len(docs) < MIN_SOURCES:
        print(f"[!] Источников {len(docs)} < {MIN_SOURCES} — серия не выходит")
        return False
    if B.MANUAL_STYLE == "aitest":
        for d in docs:
            print(f"  [{d['id']}] {d['kind']:8} {d['site']:28} {len(d['text']):6} симв. {d['title'][:70]}")
        return True
    facts = extract_facts(B, car, docs)
    if len(facts) < 10:
        print(f"[!] Фактов мало ({len(facts)}) — серия не выходит")
        return False
    # фото: из статей автожурналов (английские обзоры б/у — первыми), без чужих марок
    cand_imgs = []
    for d in sorted([d for d in docs if d["kind"] == "article"], key=lambda d: not d["lang"].startswith("en")):
        for u in d["images"][:6]:
            cand_imgs.append((u, d))
    url_doc = {u: d for u, d in cand_imgs}
    urls = B.drop_other_brand_photos([u for u, _ in cand_imgs], car["name"] + " " + car["en"])
    photos = B.download_photos(urls, state.get("photo_hashes", []), limit=AI_PHOTOS_CANDIDATES, max_candidates=60)
    print(f"[ok] Фото-кандидатов: {len(photos)}")
    previous = "\n".join(f"- {t}" for t in state.get("ai_drive_openings", [])[-5:]) or "- (це перший випуск)"
    sources = "; ".join(f"[{d['id']}] {d['site']}" for d in docs)
    table = facts_table(facts)
    prompt = AI_WRITE_TASK.format(lang=B.LANGUAGE, name=car["name"], y1=car["years"][0], y2=car["years"][1],
                                  n_sources=len(docs), n_reviews=n_reviews, previous=previous, facts=table[:60000],
                                  sources=sources, n=len(photos), last=max(len(photos) - 1, 0))
    choice = B.ask_gemini(prompt, "parts", images=[B._small_jpeg(b) for _, b, _ in photos],
                          labels=[B.photo_name(u) for u, _, _ in photos])
    messages = build_messages(B, choice, car, docs, photos, url_doc, len(docs), n_reviews)
    print(f"\n===== «ТЕСТ-ДРАЙВ від ШІ»: {car['name']}, источников {len(docs)}, отзывов {n_reviews}, "
          f"фактов {len(facts)}, сообщений {len(messages)} =====")
    for text_html, ph in messages:
        print("\n----- СООБЩЕНИЕ -----\n" + text_html)
        print(f"[ok] Длина: {B.tg_len(text_html)} из {B.CAPTION_LIMIT}; фото: {len(ph)}")
        for u, _b, _h in ph:
            print(f"     {u}")
    print("\n----- ТАБЛИЦА ФАКТОВ, ИСПОЛЬЗОВАННЫХ В ТЕКСТЕ -----")
    for f in choice.get("used_facts") or []:
        if isinstance(f, dict):
            src = [f"[{s}] {docs[s - 1]['site']}" for s in f.get("sources") or [] if isinstance(s, int) and 0 < s <= len(docs)]
            print(f"- {f.get('fact')}  ←  {', '.join(src) or 'источник не указан'}")
    print("\n----- ИСТОЧНИКИ -----")
    for d in docs:
        print(f"[{d['id']}] {d['site']} — {d['title'][:90]} — {d['url']}")
    if len(messages) < 4:
        raise RuntimeError(f"ИИ вернул слишком мало частей: {len(messages)}")
    if B.DRY_RUN:
        print("DRY_RUN: в Telegram не отправляем.")
        return True
    sent = []
    for n, (text_html, ph) in enumerate(messages, 1):
        try:
            B.send_to_telegram(text_html, ph)
            sent.extend(ph)
        except Exception as e:
            if n == 1:
                raise
            print(f"[!] Часть {n} не отправилась: {e}")
        time.sleep(B.REVIEW_PAUSE)
    today = dt.datetime.now(B.TIMEZONE).strftime("%Y-%m-%d")
    first = str((choice.get("parts") or [{}])[0].get("text", ""))[:120]
    state.setdefault("ai_drive_openings", []).append(first)
    state["ai_drive_openings"] = state["ai_drive_openings"][-10:]
    done.append(car["id"])
    state["posted"].append({"date": today, "link": f"ai-drive:{car['id']}", "headline": f"Тест-драйв від ШІ: {car['name']}",
                            "source_title": ""})
    state["slots"].append(slot)
    state["photo_hashes"] = (state.get("photo_hashes", []) + [str(fp) for _, _, fp in sent])[-B.PHOTO_MEMORY:]
    B.save_state(state)
    return True


def build_messages(B, choice, car, docs, photos, url_doc, n_sources, n_reviews):
    esc = lambda t: html.escape(str(t or "").strip().replace("—", "-").replace("–", "-"))
    model = B.EMOJI_RE.sub("", str(choice.get("model") or car["name"])).strip()
    parts = [p for p in (choice.get("parts") or []) if str(p.get("text") or "").strip()][:5]
    used, plan = set(), []
    for p in parts:
        idx = []
        for j in p.get("photos") or []:
            if isinstance(j, int) and 0 <= j < len(photos) and j not in used and len(idx) < 3 and len(used) < 10:
                used.add(j)
                idx.append(j)
        plan.append((p, idx))
    total = len(plan)
    tags = B.tag_line(choice.get("hashtags"))
    # источники: сайты, по которым больше всего фактов, + «та інші»; фото — ссылки на журналы, откуда они
    top_sites = []
    for d in docs:
        if d["site"] not in [s for s, _ in top_sites]:
            top_sites.append((d["site"], d["url"]))
    shown = top_sites[:8]
    src_line = ("📚 Джерела (" + str(n_sources) + "): " + ", ".join(
        f'<a href="{html.escape(u, quote=True)}">{esc(s)}</a>' for s, u in shown)
        + (" та інші" if len(top_sites) > len(shown) else ""))
    photo_sites = []
    for j in sorted(used):
        d = url_doc.get(photos[j][0])
        if d and d["site"] not in [s for s, _ in photo_sites]:
            photo_sites.append((d["site"], d["url"]))
    photo_line = ("📷 Фото: " + ", ".join(f'<a href="{html.escape(u, quote=True)}">{esc(s)}</a>' for s, u in photo_sites[:5])
                  if photo_sites else "")
    msgs = []
    for n, (p, idx) in enumerate(plan, 1):
        section = "" if n == 1 else f" · {esc(p.get('section'))}"
        head = f"{AI_MARK} <b>{AI_TITLE} · {esc(model)} · {n}/{total}{section}</b>"
        if n == 1 and choice.get("headline"):
            head += f"\n<b>{esc(B.EMOJI_RE.sub('', str(choice['headline'])))}</b>"
        tail = ""
        if n == total:
            tail = "\n\n" + src_line + ("\n" + photo_line if photo_line else "") + f"\n\n{esc(tags)}"
        raw = str(p.get("text") or "")
        if n == 1 and str(n_sources) not in raw:  # число источников обязательно (его считает код)
            raw += f"\n\n(Перечитано {n_sources} джерел і {n_reviews} відгуків і скарг власників.)"
        room = B.CAPTION_LIMIT - B.tg_len(head + "\n\n" + tail) - 5
        body = B._fit(esc(raw), room)
        msgs.append((f"{head}\n\n{body}{tail}", [photos[j] for j in idx]))
    return msgs
