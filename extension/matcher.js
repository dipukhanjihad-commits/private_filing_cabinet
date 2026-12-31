"use strict";
// Decides which profile detail belongs in which form field, and how to write it there.
// When unsure it picks nothing: an empty field is better than a wrong one.

const Matcher = (() => {
  // If a field mentions one of these and the detail does not, they are about different things.
  // "Father's name" must never get your own name.
  const QUALIFIERS = new Set(("father mother parent guardian spouse husband wife child sibling brother sister emergency referee reference " +
    "sponsor supervisor employer company school college university institution bank branch account passport national birth issue expiry " +
    "permanent card visa user nick maiden previous other relationship purpose tax registration certificate test program course department " +
    "agent witness nominee beneficiary billing shipping license transcript email phone number code id first middle last family").split(" "));
  // Headings above a field. A person heading rules out your own details. An organization heading only
  // rules out generic ones: "Name" under "Bank details" is the bank's, but "Gender" is still yours.
  const PEOPLE = new Set("father mother parent guardian spouse husband wife child sibling brother sister emergency referee reference sponsor supervisor agent witness nominee beneficiary".split(" "));
  const PLACES = new Set("employer company school college university institution bank".split(" "));
  // Other exams and degrees. "GPA" under "SSC" must never get your university GPA.
  const LEVELS = new Set("ssc hsc jsc psc dakhil alim master masters msc mba phd ielts toefl gre gmat sat pte duolingo trf".split(" "));
  const GENERIC = new Set("name address email phone number city state postal code country street line 1 2 town date".split(" "));
  // Labels that say little without their heading: "Type" under "Vehicle" is not "Type" under "Visa".
  const VAGUE = new Set([...GENERIC, ..."title status reason description amount category level remark remarks comment comments duration grade result score group relation relationship place issue expiry start end month year day specify code id first last other".split(" ")]);
  const PAGE_TITLE = /\b(form|application|apply|admissions?|registration|register|sign ?up|profile|portal)\b/i;
  const NOISE = new Set("a an and as at by enter for from full here if in is mandatory of on optional or per please provide required s shown the to type valid write your you applicant candidate personal present current residential details information".split(" "));
  const SAME = { no: "number", num: "number", nr: "number", tel: "phone", telephone: "phone", mobile: "phone", cell: "phone", cellphone: "phone",
    dob: "date birth", birthday: "date birth", birthdate: "date birth", given: "first", fname: "first name", firstname: "first name", lname: "last name", lastname: "last name",
    fullname: "full name", mname: "middle name", middlename: "middle name", nid: "national id number", identity: "id", expiration: "expiry", expires: "expiry", expire: "expiry",
    issued: "issue", issuing: "issue", zip: "postal code", zipcode: "postal code", postcode: "postal code", postal: "postal code", passing: "graduation",
    fathers: "father", mothers: "mother", spouses: "spouse", guardians: "guardian", emailaddress: "email", mail: "email", phonenumber: "phone number",
    sex: "gender", tin: "tax id number", cgpa: "gpa", add: "address", addr: "address", address1: "address 1", address2: "address 2", line1: "line 1", line2: "line 2" };
  const AUTOCOMPLETE = { name: "full_name", "given-name": "given_name", "additional-name": "middle_name", "family-name": "surname", email: "email", tel: "phone",
    bday: "date_of_birth", sex: "gender", "street-address": "full_address", "address-line1": "address_line1", "address-line2": "address_line2",
    "address-level2": "city", "address-level1": "state", "postal-code": "postal_code", country: "country", "country-name": "country",
    organization: "employer", "organization-title": "job_title", url: "website", "bday-day": "date_of_birth", "bday-month": "date_of_birth", "bday-year": "date_of_birth" };
  const MONTHS = "january february march april may june july august september october november december".split(" ");
  const DATE = /^(\d{4})-(\d\d)-(\d\d)$/;

  const plain = text => String(text).normalize("NFKD").replace(/\p{Mn}/gu, m => /[\u0300-\u036f]/.test(m) ? "" : m).toLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, " ").trim();

  function tokens(text, exact = false) {
    const kept = exact ? String(text) : String(text)
      .replace(/\([^)]*\)/g, " ")                                   // "(as in passport)"
      .replace(/\b(as|exactly)\s+(shown|written|it appears|appears|per|in|on)\b.*$/i, " ");
    const spaced = kept.replace(/(\p{Ll})(\p{Lu})/gu, "$1 $2").replace(/['’]s\b/g, " ");
    const short = plain(spaced)
      .replace(/\bhigher secondary( school)?( certificate)?\b/g, "hsc").replace(/\bsecondary school( certificate)?\b/g, "ssc")
      .replace(/\b(roll|registration) (number|no)\b/g, "$1");
    return short.split(" ").flatMap(t => (SAME[t] ?? t).split(" ")).filter(Boolean);
  }
  const meaningful = list => new Set(list.filter(t => !NOISE.has(t)));

  // The share of the field's words that the alias explains. 0 means "not this one".
  function score(fieldTokens, section, labelled, alias, exact) {
    const wanted = meaningful(tokens(alias, exact)), field = meaningful(fieldTokens);
    if (!wanted.size || !field.size) return 0;
    const around = new Set([...field, ...section]);
    for (const t of wanted) if (!around.has(t)) return 0;
    if (![...wanted].some(t => field.has(t))) return 0;
    for (const t of [...field, ...labelled]) if (QUALIFIERS.has(t) && !wanted.has(t)) return 0;
    for (const t of [...field, ...labelled, ...section]) if (LEVELS.has(t) && !wanted.has(t)) return 0;
    const generic = [...wanted].every(t => GENERIC.has(t));
    for (const t of section) if (!wanted.has(t) && (PEOPLE.has(t) || generic && PLACES.has(t))) return 0;
    const explained = [...field].filter(t => wanted.has(t)).length / field.size;
    return explained + wanted.size * 0.01;  // the more specific alias wins a tie
  }

  // Names a question so that the same one is recognised on another form, whatever the word order:
  // "Guardian's name" and "Name" under "Guardian details" are both "guardian name".
  function question(field) {
    const text = (field.label || field.placeholder).replace(/[\s*:]+$/, "").trim();
    if (!/\p{L}/u.test(text)) return null;  // nothing a person could recognise it by
    const own = meaningful(tokens(text, true));
    const heading = PAGE_TITLE.test(field.section) ? "" : field.section.replace(/[\s*:]+$/, "").trim();
    const vague = [...own].every(t => VAGUE.has(t));
    const added = [...meaningful(tokens(heading, true))].filter(t => !own.has(t) && (vague || PEOPLE.has(t) || PLACES.has(t) || LEVELS.has(t)));
    const signature = [...own, ...added].sort().join(" ") || plain(`${heading} ${text}`);
    return { signature: signature.slice(0, 400), label: (added.length ? `${heading}: ${text}` : text).slice(0, 200) };
  }

  function datePart(list) {
    const parts = ["day", "month", "year"].filter(p => list.includes(p));
    return parts.length === 1 ? parts[0] : null;
  }

  function bestFact(field, facts) {
    const signature = question(field)?.signature;
    const answered = signature && facts.find(f => f.signatures?.includes(signature));
    if (answered) return { fact: answered, part: null, score: 2 };
    const hint = field.autocomplete.split(/\s+/).pop();
    const section = PAGE_TITLE.test(field.section) ? new Set() : new Set([...meaningful(tokens(field.section))].filter(t => QUALIFIERS.has(t) || LEVELS.has(t)));
    const labelled = tokens(field.label);
    const other = [...section, ...labelled].some(t => PEOPLE.has(t) || PLACES.has(t));
    if (AUTOCOMPLETE[hint] && !other && !/\b(billing|shipping)\b/.test(field.autocomplete)) {
      const fact = facts.find(f => f.key === AUTOCOMPLETE[hint]);
      const part = hint.startsWith("bday-") ? hint.slice(5) : null;
      if (fact) return { fact, part, score: 1.5 };
    }
    let best = null;
    const sources = [[field.label, 1], [field.placeholder, 0.85], [field.name, 0.9], [field.htmlId, 0.85]];
    for (const [text, weight] of sources) {
      if (!tokens(text).length) continue;
      for (const fact of facts) {
        // A detail that began as a form's question is worded by that form, so it has to fit more closely.
        const list = tokens(text, fact.asked), least = fact.asked ? 0.66 : 0.5;
        const isDate = DATE.test(fact.value);
        const part = isDate ? datePart(list) : null;
        const words = part ? list.filter(t => t !== part) : [...list];
        // "Passport expiry" and the "Year" box of a birth date mean a date without saying so.
        if (isDate && (part || words.includes("expiry")) && !words.includes("date")) words.push("date");
        for (const alias of fact.aliases) {
          const points = score(words, section, labelled, alias, fact.asked) * weight;
          if (points >= least && points > (best?.score ?? 0)) best = { fact, part, score: points };
        }
      }
    }
    return best;
  }

  let countries = null;
  function countryNames(value) {  // every spelling of a country: "BD", "Bangladesh"
    if (!countries) {
      countries = new Map();
      const names = new Intl.DisplayNames(["en"], { type: "region" });
      for (let a = 65; a <= 90; a++) for (let b = 65; b <= 90; b++) {
        const code = String.fromCharCode(a, b);
        let name;
        try { name = names.of(code); } catch { continue; }
        if (name && name !== code) countries.set(plain(name), code.toLowerCase());
      }
    }
    const text = plain(value);
    const code = countries.get(text) ?? ([...countries.values()].includes(text) ? text : null);
    return code ? [code, ...[...countries].filter(([, c]) => c === code).map(([n]) => n)] : [];
  }

  function chooseOption(options, value, part) {
    let wanted = [plain(value)];
    if (part === "month") { const n = Number(value); wanted = [MONTHS[n - 1], MONTHS[n - 1].slice(0, 3), String(n), value]; }
    else if (part) wanted = [value, String(Number(value))];
    else {
      const genders = { m: "male", f: "female" };
      if (genders[wanted[0]]) wanted.push(genders[wanted[0]]);
      for (const [short, long] of Object.entries(genders)) if (wanted[0] === long) wanted.push(short);
      wanted.push(...countryNames(value));
    }
    const usable = options.filter(o => o.value !== "" || o.text);
    for (const read of [o => plain(o.text), o => plain(o.value)]) {
      for (const w of wanted) { const hit = usable.find(o => read(o) === w); if (hit) return hit; }
    }
    // "Bangladesh (BD)" or "Dhaka Division", only when exactly one option fits.
    const loose = usable.filter(o => wanted.some(w => w.length > 3 && (plain(o.text).startsWith(w + " ") || w.startsWith(plain(o.text) + " ") && plain(o.text).length > 3)));
    return loose.length === 1 ? loose[0] : null;
  }

  // Returns { value, show } or { problem }.
  function format(field, fact, part) {
    let value = fact.value;
    const date = DATE.exec(value);
    if (date && part) value = { year: date[1], month: date[2], day: date[3] }[part];
    if (field.options) {
      const option = chooseOption(field.options, value, date ? part : null);
      return option ? { value: option.value, show: option.text || option.value } : { problem: `No option matches "${value}"` };
    }
    if (field.type === "date") return date && !part ? { value, show: value } : { problem: "This field needs a full date" };
    if (field.type === "month") return date ? { value: value.slice(0, 7), show: value.slice(0, 7) } : { problem: "This field needs a month" };
    if (["time", "week", "datetime-local"].includes(field.type)) return { problem: "Fill this one by hand" };
    if (date && !part) {
      const pattern = /\b(d{1,2}|m{1,3}|y{2,4})([\/. -])(d{1,2}|m{1,3}|y{2,4})\2(d{1,2}|m{1,3}|y{2,4})\b/i.exec(`${field.placeholder} ${field.label}`);
      if (pattern) value = [pattern[1], pattern[3], pattern[4]].map(p => ({ d: date[3], m: p.length === 3 ? MONTHS[date[2] - 1].slice(0, 3).replace(/^./, c => c.toUpperCase()) : date[2],
        y: p.length === 2 ? date[1].slice(2) : date[1] })[p[0].toLowerCase()]).join(pattern[2]);
    }
    if (field.type === "number" && !/^-?\d+(\.\d+)?$/.test(value)) return { problem: "This field takes only a number" };
    if (field.type !== "textarea") value = value.replace(/\s*[\r\n]+\s*/g, ", ");
    if (field.maxLength && value.length > field.maxLength) return { problem: `Longer than the ${field.maxLength} characters allowed` };
    return { value, show: value };
  }

  // `use` is the purpose picked in the popup, such as "scholarship". When several documents fit equally
  // well, for example five CVs and no purpose, it picks none and leaves the choice to the person.
  function bestDocument(field, documents, use = "") {
    const words = meaningful(tokens(`${field.label} ${field.name} ${field.htmlId}`));
    let best = null, top = 0;
    for (const doc of documents) {
      const type = [...meaningful(tokens(doc.doc_type))], variant = [...meaningful(tokens(doc.variant))];
      const aliases = { resume_cv: ["cv", "resume"] }[doc.doc_type] ?? [];
      const typed = type.every(t => words.has(t)) || aliases.some(a => words.has(a));
      const named = variant.some(t => /\p{L}{3}/u.test(t)) && variant.every(t => words.has(t));  // "HSC certificate"
      if (!typed && !named) continue;
      let points = new Set([...type, ...variant].filter(t => words.has(t))).size + (named ? 0.5 : 0);
      if (!doc.variant) points += 0.1;  // the main passport, not the one marked "Old"
      if (use && doc.use_for === use) points += 0.5;
      if (use && doc.use_for && doc.use_for !== use) points -= 0.3;
      if (points > top) { top = points; best = doc; }
      else if (points === top) best = null;
    }
    return best;
  }

  // PDF unless the form accepts only images.
  function pickFile(accept, doc) {
    const rule = accept.toLowerCase();
    const image = doc.images[0], png = image.filename.endsWith(".png");
    if (!rule || /pdf|\*\/\*/.test(rule)) return { file: doc.pdf, type: "application/pdf" };
    if (/image\/\*/.test(rule) || (png ? /png/ : /jpe?g/).test(rule)) return { file: image, type: png ? "image/png" : "image/jpeg" };
    return null;
  }

  return { bestFact, question, format, bestDocument, pickFile };
})();
if (typeof module !== "undefined") module.exports = Matcher;
