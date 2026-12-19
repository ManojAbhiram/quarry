// Only use a stated country or location. A domain and a compliance region
// can both differ from the location of the company being reviewed.
const countries = new Intl.DisplayNames(['en'], { type: 'region' })
const groups = {
  Europe: 'AL AD AT BY BE BA BG HR CY CZ DK EE FI FR DE GR HU IS IE IT XK LV LI LT LU MT MD MC ME NL MK NO PL PT RO RU SM RS SK SI ES SE CH UA GB VA',
  Asia: 'AF AM AZ BH BD BT BN KH CN GE HK IN ID IR IQ IL JP JO KZ KW KG LA LB MO MY MV MN MM NP KP OM PK PS PH QA SA SG KR LK SY TW TJ TH TL TR TM AE UZ VN YE',
}
const aliases = new Map([
  ['uk', 'GB'], ['u.k.', 'GB'], ['england', 'GB'], ['scotland', 'GB'], ['wales', 'GB'], ['northern ireland', 'GB'],
  ['usa', 'US'], ['u.s.', 'US'], ['u.s.a.', 'US'], ['united states of america', 'US'], ['uae', 'AE'],
])
const codes = 'AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW'.split(' ')
for (const code of codes) aliases.set(countries.of(code).toLowerCase(), code)

export function countryOf(lead) {
  const explicit = String(lead.country_code || lead.country || '').trim()
  if (codes.includes(explicit.toUpperCase())) return explicit.toUpperCase()
  const named = aliases.get(explicit.toLowerCase())
  if (named) return named
  const place = String(lead.location || '').split(/[,;/|]/).at(-1).trim()
  if (['US', 'GB'].includes(place)) return place
  return aliases.get(place.toLowerCase()) || 'Unknown'
}

export function geoOptions(leads) {
  const present = [...new Set(leads.map(countryOf))].filter((code) => code !== 'Unknown')
  return [
    { value: 'All', label: 'Any region' },
    ...present.map((code) => ({ value: code, label: countries.of(code) })).sort((a, b) => a.label.localeCompare(b.label)),
    ...Object.keys(groups),
    { value: 'Unknown', label: 'Country unknown' },
  ]
}

export function inGeography(lead, value) {
  const code = countryOf(lead)
  if (groups[value]) return groups[value].split(' ').includes(code) || lead.location?.toLowerCase() === value.toLowerCase()
  return code === value
}
