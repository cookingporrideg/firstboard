use crate::models::QQGroupContact;
use regex::Regex;
use std::collections::HashSet;
use url::Url;

/// Extract only QQ group evidence that is explicitly present in project text.
///
/// Official invitation URLs and labelled 5-12 digit group numbers are handled
/// independently. A number is paired with an URL only when both occur on the
/// same line; a bare number never causes an invitation URL to be fabricated.
pub fn extract_qq_group_contacts(plain_text: &str) -> Vec<QQGroupContact> {
    if plain_text.trim().is_empty() {
        return Vec::new();
    }

    let decoded = html_escape::decode_html_entities(plain_text).into_owned();
    let url_re = Regex::new(r#"(?i)https?://(?:qm|jq|qun)\.qq\.com/[^\s<>\"'，。；】）]+"#)
        .expect("constant QQ URL regex");
    let number_re = Regex::new(
        r"(?i)(?:QQ\s*(?:交流群|群)|Q\s*群|交流群|群号)\s*(?:号|号码)?\s*(?:为|是)?\s*[:：#＃]?\s*([1-9][0-9]{4,11})",
    )
    .expect("constant QQ number regex");

    let mut contacts = Vec::new();
    let mut seen_urls = HashSet::new();
    let mut seen_numbers = HashSet::new();

    for url_match in url_re.find_iter(&decoded) {
        let raw_url = trim_url_tail(url_match.as_str());
        let normalized = normalize_official_qq_url(raw_url);
        let Some(url) = normalized else {
            continue;
        };
        if !seen_urls.insert(url.clone()) {
            continue;
        }

        let line_start = decoded[..url_match.start()]
            .rfind('\n')
            .map_or(0, |index| index + 1);
        let context = &decoded[line_start..url_match.start()];
        let number = find_group_numbers(context, &number_re)
            .into_iter()
            .last()
            .unwrap_or_default();
        if !number.is_empty() {
            seen_numbers.insert(number.clone());
        }
        contacts.push(QQGroupContact {
            url,
            number,
            ..QQGroupContact::default()
        });
    }

    for number in find_group_numbers(&decoded, &number_re) {
        if seen_numbers.insert(number.clone()) {
            contacts.push(QQGroupContact {
                number,
                ..QQGroupContact::default()
            });
        }
    }

    contacts.truncate(4);
    contacts
}

fn trim_url_tail(value: &str) -> &str {
    value.trim_end_matches(|character| {
        matches!(character, ')' | '.' | ',' | ';' | '，' | '。' | '；' | ']')
    })
}

fn normalize_official_qq_url(raw_url: &str) -> Option<String> {
    let parsed = Url::parse(raw_url).ok()?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return None;
    }
    let host = parsed.host_str()?.to_ascii_lowercase();
    if !matches!(host.as_str(), "qm.qq.com" | "jq.qq.com" | "qun.qq.com") {
        return None;
    }
    if host == "qm.qq.com"
        && !(parsed.path().starts_with("/q/") || parsed.path() == "/cgi-bin/qm/qr")
    {
        return None;
    }
    if host == "jq.qq.com"
        && !parsed
            .query_pairs()
            .any(|(key, _)| key.eq_ignore_ascii_case("k"))
    {
        return None;
    }

    let mut normalized = parsed;
    normalized.set_scheme("https").ok()?;
    Some(normalized.into())
}

fn find_group_numbers(text: &str, number_re: &Regex) -> Vec<String> {
    let mut numbers = Vec::new();
    for captures in number_re.captures_iter(text) {
        let whole = captures.get(0).expect("whole QQ number match");
        let number = captures.get(1).expect("QQ number capture").as_str();
        if text[whole.end()..]
            .chars()
            .next()
            .is_some_and(|character| character.is_ascii_digit())
        {
            continue;
        }
        numbers.push(number.to_owned());
    }
    numbers
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn thirteen_digit_value_is_not_truncated() {
        assert!(extract_qq_group_contacts("QQ群：1234567890123").is_empty());
    }

    #[test]
    fn html_entities_are_decoded_before_validation() {
        let groups = extract_qq_group_contacts("群号：12345 https://jq.qq.com/?_wv=1027&amp;k=abc");
        assert_eq!(groups[0].number, "12345");
        assert_eq!(groups[0].url, "https://jq.qq.com/?_wv=1027&k=abc");
    }
}
