use firstboard_core::extract_qq_group_contacts;

#[test]
fn extracts_real_invites_numbers_html_and_deduplicates() {
    let groups = extract_qq_group_contacts(
        "QQ交流群：123456789，点击 http://qm.qq.com/q/AbC_123 加入。\n\
         备用群号：987654321；重复链接 https://qm.qq.com/q/AbC_123\n\
         另一个群 https://jq.qq.com/?_wv=1027&amp;k=Zyx987\n\
         群号 55555 https://qun.qq.com/join/index.html",
    );
    assert_eq!(groups[0].url, "https://qm.qq.com/q/AbC_123");
    assert_eq!(groups[0].number, "123456789");
    assert!(groups
        .iter()
        .any(|group| group.url == "https://jq.qq.com/?_wv=1027&k=Zyx987"));
    assert!(groups
        .iter()
        .any(|group| group.url.is_empty() && group.number == "987654321"));
    assert_eq!(
        groups
            .iter()
            .filter(|group| group.url == "https://qm.qq.com/q/AbC_123")
            .count(),
        1
    );
}

#[test]
fn enforces_official_hosts_paths_and_numeric_boundaries() {
    let groups = extract_qq_group_contacts(
        "恶意 https://qm.qq.com.evil.example/q/fake\n\
         错误路径 https://qm.qq.com/not-an-invite\n\
         缺少key https://jq.qq.com/?_wv=1027\n\
         QQ群：1234 和 1234567890123\n\
         正常群号：12345",
    );
    assert_eq!(groups.len(), 1);
    assert_eq!(groups[0].number, "12345");
    assert!(groups[0].url.is_empty());
}

#[test]
fn pairs_only_on_the_same_line_and_never_fabricates_urls() {
    let groups = extract_qq_group_contacts(
        "群号：11111\nhttps://qm.qq.com/q/only_url\nQQ群 22222 https://qm.qq.com/q/paired",
    );
    let first_url = groups
        .iter()
        .find(|group| group.url.ends_with("only_url"))
        .expect("first URL");
    assert!(first_url.number.is_empty());
    let paired = groups
        .iter()
        .find(|group| group.url.ends_with("paired"))
        .expect("paired URL");
    assert_eq!(paired.number, "22222");
    let plain = groups
        .iter()
        .find(|group| group.number == "11111")
        .expect("plain group number");
    assert!(plain.url.is_empty());
}
