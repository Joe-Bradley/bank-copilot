from retrieval import ProductSource, retrieve_product_context


GROWTH_ACCOUNT = ProductSource(file="knowledge/products.md", section="星河成长账户")
RETIREMENT_DEPOSIT = ProductSource(file="knowledge/products.md", section="稳享养老存款")


def test_known_product_returns_context():
    result = retrieve_product_context(
        "星河成长账户最低起存金额是多少？"
    )

    context = result.context
    assert context is not None
    assert "星河成长账户" in context
    assert "100元" in context
    assert result.sources == [GROWTH_ACCOUNT]


def test_unknown_product_returns_no_context_or_sources():
    result = retrieve_product_context(
        "月亮账户最低起存金额是多少？"
    )

    assert result.context is None
    assert result.sources == []


def test_multiple_products_return_all_context():
    result = retrieve_product_context(
        "比较星河成长账户和稳享养老存款的最低起存金额"
    )

    context = result.context
    assert context is not None
    assert "星河成长账户" in context
    assert "100元" in context
    assert "稳享养老存款" in context
    assert "10,000元" in context
    assert result.sources == [GROWTH_ACCOUNT, RETIREMENT_DEPOSIT]


def test_product_aliases_do_not_duplicate_context():
    result = retrieve_product_context(
        "星河成长账户和成长账户有什么区别？"
    )

    context = result.context
    assert context is not None
    assert context.count("## 星河成长账户") == 1
    assert result.sources == [GROWTH_ACCOUNT]


def test_follow_up_uses_product_from_user_history():
    history = [
        {
            "role": "user",
            "content": "星河成长账户最低起存金额是多少？",
        },
        {
            "role": "assistant",
            "content": "最低起存金额是100元。",
        },
    ]

    result = retrieve_product_context(
        "那在哪里办理？",
        history=history,
    )

    context = result.context
    assert context is not None
    assert "星河成长账户" in context
    assert "办理渠道：手机银行、营业网点" in context
    assert result.sources == [GROWTH_ACCOUNT]
