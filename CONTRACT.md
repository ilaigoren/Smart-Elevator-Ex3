# חוזה JSON משותף – מערכת הקצאת מעליות חכמה (מטלה 3)

## חלק א' – הסבר ותיעוד

### 1. מטרת החוזה
החוזה מגדיר את הנתונים שעוברים בין רכיבי המערכת, כדי שכל אלגוריתם בכיתה יוכל לעבוד עם כל סימולטור או מחולל בקשות:

```
מחולל בקשות ──requests.csv──► סימולטור / מכשיר קצה ──Request──► אלגוריתם
                                       ▲                              │
                                       └──────────Response────────────┘
                                       └──ElevatorState (דיווח מצב)──►
סימולטור ──output.csv──► ניתוח תוצאות / GUI
```

### 2. מוסכמות כלליות
| נושא | הגדרה |
|---|---|
| זמן | שניות מתחילת הסימולציה (t=0), מספר עשרוני. לא שעון אמיתי |
| קומות | מספרים שלמים. שלילי = מרתף, 0 = קרקע |
| מהירות ותאוצה | נמדדות בקומות (לא במטרים): קומות/שנייה, קומות/שנייה² |
| משקל | ק"ג |
| שמות מפתחות | `snake_case` באנגלית |
| מפתחות נוספים | אסורים בכל מקום. מפתח שלא מוגדר בחוזה = קובץ לא תקין |

### 3. קבוצת קומות – `Floors`
משמשת גם להגדרת קומות הבניין וגם להגדרת הקומות של כל מעלית. אפשר לכתוב אותה בשתי צורות:

| צורה | דוגמה | משמעות |
|---|---|---|
| טווח | `{"min": -2, "max": 20}` | כל הקומות מ-2- עד 20 כולל |
| מערך | `[0, 10, 11, 12]` | רק הקומות הרשומות (למעלית שמדלגת על קומות) |

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `min` | שלם | ✓ | הקומה הנמוכה בטווח (כולל) |
| `max` | שלם | ✓ | הקומה הגבוהה בטווח (כולל), `max ≥ min` |

במערך: לפחות קומה אחת, ובלי כפילויות.

### 4. קובץ הקונפיגורציה – `SimulationConfig` (שורש הקובץ)
נשלח פעם אחת, לפני כל הבקשות, לאלגוריתם ולמחולל.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `seed` | שלם | ✓ | **גרעין אקראיות.** כל ערך אקראי בריצה (למשל זמן הכניסה של כל נוסע) מוגרל ממחולל מספרים אקראיים שמאותחל במספר הזה. אותו קובץ עם אותו seed נותן אותה ריצה בדיוק בכל סימולטור, ולכן אפשר להשוות בין אלגוריתמים בצורה הוגנת |
| `building` | `Building` | ✓ | הגדרת הבניין והמעליות |

### 5. בניין – `Building`
| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `name` | מחרוזת | ✓ | שם הבניין |
| `address` | מחרוזת | | כתובת. מידע בלבד |
| `floors` | `Floors` | ✓ | כל הקומות הקיימות בבניין |
| `metadata` | `BuildingMetadata` | | מידע נוסף מוגדר (סעיף 6) |
| `elevators` | מערך של `Elevator` | ✓ | כל המעליות בבניין, לפחות אחת |

### 6. מטא-דאטה של הבניין – `BuildingMetadata`
כל המפתחות אופציונליים, ואין מפתחות חופשיים, כדי למנוע טעויות פרסור. אלגוריתם יכול להשתמש במידע הזה כרמז.

| מפתח | סוג | הסבר |
|---|---|---|
| `building_type` | אחד מ: `office`, `residential`, `hotel`, `hospital`, `mixed` | סוג הבניין. רומז על דפוס התנועה, למשל עומס בוקר כלפי מעלה בבניין משרדים |
| `lobby_floor` | שלם | קומת הכניסה הראשית, שממנה מתחילות או בה מסתיימות רוב הנסיעות. חייבת להיות אחת מקומות הבניין |
| `occupants` | שלם ≥ 0 | מספר משוער של אנשים בבניין |
| `timezone` | מחרוזת | אזור זמן IANA, למשל `Asia/Jerusalem`. לתצוגה בלבד |
| `notes` | מחרוזת | טקסט חופשי לבני אדם. תוכנות לא אמורות לפרסר אותו |

### 7. מעלית – נתונים סטטיים – `Elevator`
**מודל התנועה:** תאוצה קבועה עד המהירות המרבית, נסיעה במהירות קבועה, ואז האטה קבועה בגודל ששווה לתאוצה.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `id` | מחרוזת | ✓ | מזהה ייחודי, למשל `"E1"` |
| `floors` | `Floors` | ✓ | הקומות שהמעלית עוצרת בהן. תת-קבוצה של קומות הבניין |
| `initial_floor` | שלם | ✓ | הקומה שבה המעלית עומדת ב-t=0, בלי תנועה ועם דלתות סגורות. כך הסימולטור והאלגוריתם מתחילים מאותו מצב ידוע |
| `max_weight_kg` | מספר > 0 | ✓ | משקל נוסעים מרבי, בק"ג |
| `max_persons` | שלם ≥ 1 | ✓ | מספר נוסעים מרבי בבת אחת |
| `door_open_s` | מספר ≥ 0 | ✓ | שניות מעצירת המעלית ועד שהדלתות פתוחות לגמרי |
| `door_close_s` | מספר ≥ 0 | ✓ | שניות מתחילת סגירת הדלתות ועד שהמעלית יכולה לנוע |
| `max_speed_floors_per_s` | מספר > 0 | ✓ | מהירות מרבית, בקומות לשנייה |
| `acceleration_floors_per_s2` | מספר > 0 | ✓ | תאוצה קבועה, בקומות לשנייה². ההאטה שווה לה |
| `boarding_time_s` | אובייקט | ✓ | זמן כניסה של נוסע אחד (ראו בהמשך) |

**`boarding_time_s`:** זמן הכניסה של נוסע **אחד**, ואותו זמן משמש גם ליציאה. זה משתנה אקראי בהתפלגות נורמלית, שמוגרל מה-`seed`. אם הערך שהוגרל קטן מ-`min`, משתמשים ב-`min`. בלי המגבלה הזו, התפלגות נורמלית יכולה לתת זמן שלילי.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `mean` | מספר > 0 | ✓ | ממוצע, בשניות |
| `std` | מספר ≥ 0 | ✓ | סטיית תקן, בשניות. 0 = תמיד בדיוק הממוצע |
| `min` | מספר ≥ 0 | ✓ | הערך המינימלי, בשניות. `min ≤ mean` |

### 8. מצב מעלית – נתונים דינמיים – `ElevatorState`
המכשיר בקצה (מעלית אמיתית או ESP32), או הסימולטור, שולח את ההודעה הזו לאלגוריתם. האלגוריתם מחזיק מודל פנימי משלו של כל מעלית, והדיווח הזה מאפשר לו לתקן את המודל לפי מה שקורה בפועל, למשל עיכוב בדלתות או מעלית מלאה.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `elevator_id` | מחרוזת | ✓ | מזהה המעלית, כמו ב-`Elevator.id` |
| `time_s` | מספר ≥ 0 | ✓ | רגע הדיווח |
| `floor` | שלם | ✓ | הקומה הנוכחית, רק קומות שלמות. בזמן תנועה מדווחים את הקומה האחרונה שהמעלית עברה |
| `queue` | מערך שלמים | ✓ | תור העצירות לפי הסדר. האיבר הראשון הוא העצירה הבאה. מערך ריק = המעלית פנויה |
| `persons` | שלם ≥ 0 | | כמה נוסעים במעלית, אם יש חיישן |
| `load_kg` | מספר ≥ 0 | | העומס הנוכחי מחיישן המשקל, בק"ג |

### 9. בקשה – `Request`
קריאה של נוסע **אחד** בשיטת חיוג יעד (destination dispatch): ברגע `time_s` נוסע בקומה `src` מבקש להגיע לקומה `dst`. הבקשה נשלחת מהסימולטור או מהמכשיר אל האלגוריתם.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `request_id` | מחרוזת | ✓ | מזהה ייחודי בריצה, למשל `"R1"` |
| `time_s` | מספר ≥ 0 | ✓ | רגע הקריאה |
| `src` | שלם | ✓ | הקומה שבה הנוסע מחכה |
| `dst` | שלם | ✓ | הקומה שאליה הוא רוצה להגיע |

אם המעלית שהוקצתה מגיעה מלאה, הנוסע שולח בקשה חדשה עם `request_id` חדש.

### 10. תשובה – `Response`
התשובה של האלגוריתם: איזו מעלית תשרת את הבקשה. ההקצאה סופית, והאלגוריתם מעדכן את התורים הפנימיים שלו בהתאם.

| מפתח | סוג | חובה | הסבר |
|---|---|---|---|
| `request_id` | מחרוזת | ✓ | הבקשה שהתשובה עונה עליה |
| `elevator_id` | מחרוזת | ✓ | המעלית שהוקצתה. חייבת לשרת גם את `src` וגם את `dst` |

### 11. קובץ בקשות – `requests.csv`
זה הפלט של מחולל הבקשות והקלט של הסימולטור. כל שורה זהה במשמעותה ל-`Request`.
- קידוד UTF-8, מפריד `,`, ונקודה עשרונית `.`.
- שורת כותרת בדיוק כך: `request_id,time_s,src,dst`
- השורות ממוינות לפי `time_s` בסדר עולה. בזמן זהה, לפי `request_id`.

```csv
request_id,time_s,src,dst
R1,3.10,0,7
R2,9.85,0,12
```

### 12. קובץ פלט של הסימולטור – `output.csv`
כותרת: `request_id,time_s,src,dst,elevator_id,event,floor`

**למה הפורמט הזה:**
- **אותן עמודות כמו בקובץ הבקשות, ועוד שתיים.** אותו קוד קורא את שני הקבצים, וזו גם הדרישה בסעיף 10 במטלה.
- **שורה לכל נוסע בכל אירוע.** אין רשימות בתוך תאים, ולכן אין טעויות פרסור. כל השורות עם אותם `elevator_id`, `floor` ו-`time_s` מתארות עצירה אחת.
- **שלוש שורות לכל בקשה.** מספיק בהן כדי לחשב מהקובץ את כל המדדים, וגם לבנות מהן GUI.

| `event` | `time_s` | `floor` | משמעות |
|---|---|---|---|
| `ASSIGN` | זמן הבקשה | `src` | האלגוריתם בחר מעלית |
| `PICKUP` | הרגע שבו הדלתות נפתחו ב-`src` | `src` | הנוסע נכנס |
| `DROPOFF` | הרגע שבו הדלתות נפתחו ב-`dst` | `dst` | הנוסע יצא |

**מדדים:**
- זמן המתנה = `PICKUP − ASSIGN`
- זמן נסיעה = `DROPOFF − PICKUP`
- **זמן כולל = `DROPOFF − ASSIGN`**. זה המדד שהאלגוריתם צריך למזער.

```csv
request_id,time_s,src,dst,elevator_id,event,floor
R1,3.10,0,7,E1,ASSIGN,0
R1,5.10,0,7,E1,PICKUP,0
R1,22.22,0,7,E1,DROPOFF,7
```

### 13. כללים שהסכמה לא בודקת (חובה לבדוק בקוד)
1. מזהי המעליות ייחודיים.
2. הקומות של כל מעלית הן תת-קבוצה של קומות הבניין.
3. `initial_floor` היא אחת מהקומות של המעלית.
4. בטווח קומות, `max ≥ min`.
5. בזמן הכניסה, `min ≤ mean`.
6. בכל בקשה `src ≠ dst`, ויש לפחות מעלית אחת שעוצרת גם ב-`src` וגם ב-`dst`.
7. `lobby_floor` היא אחת מקומות הבניין.
8. ב-`Response`, המעלית שהוקצתה עוצרת גם ב-`src` וגם ב-`dst` של הבקשה.

---

## חלק ב' – הגדרות טכניות

### קובץ הסכמה – `elevator-contract.schema.json`
JSON Schema (draft 2020-12). השורש מתאר את קובץ הקונפיגורציה, ושאר ההודעות מוגדרות תחת `$defs`.

| הגדרה | שימוש |
|---|---|
| `SimulationConfig` | קובץ הקונפיגורציה (שורש) |
| `Building`, `BuildingMetadata`, `Elevator`, `Floors` | חלקים של הקונפיגורציה |
| `ElevatorState` | דיווח מצב מעלית |
| `Request` | בקשה |
| `Response` | תשובת האלגוריתם |
| `RequestsCsvRow` | שורה בקובץ `requests.csv` |
| `OutputCsvRow` | שורה בקובץ `output.csv` |

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "Smart Elevator Allocation - Shared Class Contract",
  "$ref": "#/$defs/SimulationConfig",
  "$defs": {
    "Floors": {
      "oneOf": [
        {
          "type": "object",
          "properties": {
            "min": {
              "type": "integer"
            },
            "max": {
              "type": "integer"
            }
          },
          "required": [
            "min",
            "max"
          ],
          "additionalProperties": false
        },
        {
          "type": "array",
          "items": {
            "type": "integer"
          },
          "minItems": 1,
          "uniqueItems": true
        }
      ]
    },
    "SimulationConfig": {
      "type": "object",
      "properties": {
        "seed": {
          "type": "integer"
        },
        "building": {
          "$ref": "#/$defs/Building"
        }
      },
      "required": [
        "seed",
        "building"
      ],
      "additionalProperties": false
    },
    "Building": {
      "type": "object",
      "properties": {
        "name": {
          "type": "string",
          "minLength": 1
        },
        "address": {
          "type": "string"
        },
        "floors": {
          "$ref": "#/$defs/Floors"
        },
        "metadata": {
          "$ref": "#/$defs/BuildingMetadata"
        },
        "elevators": {
          "type": "array",
          "items": {
            "$ref": "#/$defs/Elevator"
          },
          "minItems": 1
        }
      },
      "required": [
        "name",
        "floors",
        "elevators"
      ],
      "additionalProperties": false
    },
    "BuildingMetadata": {
      "type": "object",
      "properties": {
        "building_type": {
          "enum": [
            "office",
            "residential",
            "hotel",
            "hospital",
            "mixed"
          ]
        },
        "lobby_floor": {
          "type": "integer"
        },
        "occupants": {
          "type": "integer",
          "minimum": 0
        },
        "timezone": {
          "type": "string"
        },
        "notes": {
          "type": "string"
        }
      },
      "additionalProperties": false
    },
    "Elevator": {
      "type": "object",
      "properties": {
        "id": {
          "type": "string",
          "minLength": 1
        },
        "floors": {
          "$ref": "#/$defs/Floors"
        },
        "initial_floor": {
          "type": "integer"
        },
        "max_weight_kg": {
          "type": "number",
          "exclusiveMinimum": 0
        },
        "max_persons": {
          "type": "integer",
          "minimum": 1
        },
        "door_open_s": {
          "type": "number",
          "minimum": 0
        },
        "door_close_s": {
          "type": "number",
          "minimum": 0
        },
        "max_speed_floors_per_s": {
          "type": "number",
          "exclusiveMinimum": 0
        },
        "acceleration_floors_per_s2": {
          "type": "number",
          "exclusiveMinimum": 0
        },
        "boarding_time_s": {
          "type": "object",
          "properties": {
            "mean": {
              "type": "number",
              "exclusiveMinimum": 0
            },
            "std": {
              "type": "number",
              "minimum": 0
            },
            "min": {
              "type": "number",
              "minimum": 0
            }
          },
          "required": [
            "mean",
            "std",
            "min"
          ],
          "additionalProperties": false
        }
      },
      "required": [
        "id",
        "floors",
        "initial_floor",
        "max_weight_kg",
        "max_persons",
        "door_open_s",
        "door_close_s",
        "max_speed_floors_per_s",
        "acceleration_floors_per_s2",
        "boarding_time_s"
      ],
      "additionalProperties": false
    },
    "ElevatorState": {
      "type": "object",
      "properties": {
        "elevator_id": {
          "type": "string"
        },
        "time_s": {
          "type": "number",
          "minimum": 0
        },
        "floor": {
          "type": "integer"
        },
        "queue": {
          "type": "array",
          "items": {
            "type": "integer"
          }
        },
        "persons": {
          "type": "integer",
          "minimum": 0
        },
        "load_kg": {
          "type": "number",
          "minimum": 0
        }
      },
      "required": [
        "elevator_id",
        "time_s",
        "floor",
        "queue"
      ],
      "additionalProperties": false
    },
    "Request": {
      "type": "object",
      "properties": {
        "request_id": {
          "type": "string",
          "minLength": 1
        },
        "time_s": {
          "type": "number",
          "minimum": 0
        },
        "src": {
          "type": "integer"
        },
        "dst": {
          "type": "integer"
        }
      },
      "required": [
        "request_id",
        "time_s",
        "src",
        "dst"
      ],
      "additionalProperties": false
    },
    "Response": {
      "type": "object",
      "properties": {
        "request_id": {
          "type": "string"
        },
        "elevator_id": {
          "type": "string"
        }
      },
      "required": [
        "request_id",
        "elevator_id"
      ],
      "additionalProperties": false
    },
    "RequestsCsvRow": {
      "$ref": "#/$defs/Request"
    },
    "OutputCsvRow": {
      "type": "object",
      "properties": {
        "request_id": {
          "type": "string"
        },
        "time_s": {
          "type": "number",
          "minimum": 0
        },
        "src": {
          "type": "integer"
        },
        "dst": {
          "type": "integer"
        },
        "elevator_id": {
          "type": "string"
        },
        "event": {
          "enum": [
            "ASSIGN",
            "PICKUP",
            "DROPOFF"
          ]
        },
        "floor": {
          "type": "integer"
        }
      },
      "required": [
        "request_id",
        "time_s",
        "src",
        "dst",
        "elevator_id",
        "event",
        "floor"
      ],
      "additionalProperties": false
    }
  }
}
```

### קובץ דוגמה – `example.config.json`
קונפיגורציה תקינה לפי הסכמה (נבדקה):
```json
{
  "seed": 42,
  "building": {
    "name": "Ariel Tower",
    "address": "1 Science Park, Ariel",
    "floors": { "min": -2, "max": 20 },
    "metadata": { "building_type": "office", "lobby_floor": 0, "occupants": 900, "timezone": "Asia/Jerusalem" },
    "elevators": [
      {
        "id": "E1",
        "floors": { "min": -2, "max": 20 },
        "initial_floor": 0,
        "max_weight_kg": 1000,
        "max_persons": 13,
        "door_open_s": 2.0,
        "door_close_s": 2.5,
        "max_speed_floors_per_s": 0.8,
        "acceleration_floors_per_s2": 0.3,
        "boarding_time_s": { "mean": 1.2, "std": 0.3, "min": 0.3 }
      },
      {
        "id": "E2",
        "floors": [0, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
        "initial_floor": 10,
        "max_weight_kg": 1600,
        "max_persons": 20,
        "door_open_s": 1.8,
        "door_close_s": 2.2,
        "max_speed_floors_per_s": 1.2,
        "acceleration_floors_per_s2": 0.4,
        "boarding_time_s": { "mean": 1.0, "std": 0.2, "min": 0.3 }
      }
    ]
  }
}
```
