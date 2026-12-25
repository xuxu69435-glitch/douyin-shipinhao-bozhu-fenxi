from app.creator_patterns import group_labels, DOMAINS, TOPICS


def test_count_each_work_once_preserving_its_real_topic_anchor():
    subjects = {"灯光展示": {"a": [], "b": []}, "键盘灯效": {"a": [{"video_id": "a"}]},
                "音效": {"c": [{"video_id": "c"}]}}
    rows = group_labels(subjects, TOPICS, 3)
    assert rows[0]["count"] == 2 and rows[0]["percentage"] == 66.67
    assert rows[0]["supported_works"] == 1 and rows[0]["evidence"] == [{"video_id": "a"}]
    assert len(rows) == 2 and len(rows[0]["labels"]) == 2


def test_grouping_stable_for_unseen_products_and_model_numbers():
    names = ["露营帐篷搭建分享", "露营帐篷搭建演示", "户外装备 X100", "户外装备 X101"]
    labels = {x:{i:[]} for i,x in enumerate(names)}
    groups = group_labels(labels, TOPICS, 4)
    assert len(groups) == 3 and groups[0]["count"] == 2
    assert groups == group_labels(dict(reversed(list(labels.items()))), TOPICS, 4)


def test_domain_groups_do_not_fold_mixed_labels_into_a_single_topic():
    names = ["键盘改装", "数码科技与游戏外设", "旅游与键盘", "城市旅游"]
    groups = group_labels({x:{i:[]} for i,x in enumerate(names)}, DOMAINS, 4)
    assert groups[0]["name"] == "数码外设" and groups[0]["count"] == 2
    assert len(groups) == 3
