from __future__ import annotations

from typing import Any


def _recv_type(ws: Any, event_type: str, attempts: int = 20) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def test_feed_posts_tags_filters_pagination_and_public_media(
    client: Any, make_user: Any
) -> None:
    author = make_user("feed-author")
    viewer = make_user("feed-viewer")

    upload_resp = client.post(
        "/api/uploads",
        headers={**author["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "cover.png"},
        content=b"public-feed-image",
    )
    assert upload_resp.status_code == 201
    upload = upload_resp.json()["upload"]
    private_upload = client.post(
        "/api/uploads",
        headers={**author["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "private.png"},
        content=b"private-image",
    ).json()["upload"]

    # A non-public upload is not readable by another user.
    private_read = client.get(
        f"/api/media/{private_upload['id']}", headers=viewer["headers"]
    )
    assert private_read.status_code in {403, 404}

    first = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={
            "content": "刚把深夜听歌清单整理完了 #音乐 #日常",
            "tags": ["音乐"],
            "uploadIds": [upload["id"]],
        },
    )
    assert first.status_code == 201, first.text
    post1 = first.json()["post"]
    assert post1["authorType"] == "user"
    assert post1["author"]["id"] == author["user"]["id"]
    assert post1["tags"] == ["音乐", "日常"]
    assert post1["attachments"][0]["id"] == upload["id"]
    assert post1["likeCount"] == 0
    assert post1["replyCount"] == 0
    assert post1["likedByMe"] is False

    # Any logged-in user can fetch media used by a non-deleted feed post.
    public_media = client.get(
        f"/api/media/{upload['id']}", headers=viewer["headers"]
    )
    assert public_media.status_code == 200
    assert public_media.content == b"public-feed-image"

    post2 = client.post(
        "/api/feed/posts",
        headers=viewer["headers"],
        json={"content": "今天天气不错，适合散步"},
    ).json()["post"]
    post3 = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "整理了一份音乐节攻略", "tags": ["音乐", "#攻略"]},
    ).json()["post"]
    assert post3["tags"] == ["音乐", "攻略"]

    feed = client.get("/api/feed/posts", headers=author["headers"]).json()
    assert [post["id"] for post in feed["posts"]] == [
        post3["id"],
        post2["id"],
        post1["id"],
    ]
    assert feed["hasMore"] is False

    page1 = client.get(
        "/api/feed/posts",
        headers=author["headers"],
        params={"limit": 2},
    ).json()
    assert [post["id"] for post in page1["posts"]] == [
        post3["id"],
        post2["id"],
    ]
    assert page1["hasMore"] is True

    page2 = client.get(
        "/api/feed/posts",
        headers=author["headers"],
        params={
            "limit": 2,
            "before": post2["createdAt"],
            "beforeId": post2["id"],
        },
    ).json()
    assert [post["id"] for post in page2["posts"]] == [post1["id"]]
    assert page2["hasMore"] is False

    tag_filtered = client.get(
        "/api/feed/posts",
        headers=author["headers"],
        params={"tag": "音乐"},
    ).json()
    assert {post["id"] for post in tag_filtered["posts"]} == {
        post1["id"],
        post3["id"],
    }

    keyword_filtered = client.get(
        "/api/feed/posts",
        headers=author["headers"],
        params={"q": "天气"},
    ).json()
    assert [post["id"] for post in keyword_filtered["posts"]] == [post2["id"]]

    detail = client.get(
        f"/api/feed/posts/{post1['id']}", headers=viewer["headers"]
    )
    assert detail.status_code == 200
    assert detail.json()["post"]["id"] == post1["id"]
    assert detail.json()["replies"] == []

    empty = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "   ", "uploadIds": []},
    )
    assert empty.status_code == 400
    assert empty.json()["error"]["code"] == "VALIDATION_ERROR"

    cross_owner = client.post(
        "/api/feed/posts",
        headers=viewer["headers"],
        json={"content": "借用图片", "uploadIds": [upload["id"]]},
    )
    assert cross_owner.status_code == 403


def test_feed_likes_idempotent_and_ws_broadcast(
    client: Any, make_user: Any
) -> None:
    author = make_user("like-author")
    fan = make_user("like-fan")
    other = make_user("like-other")

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": author["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        created = client.post(
            "/api/feed/posts",
            headers=author["headers"],
            json={"content": "喜欢的话点个赞"},
        )
        assert created.status_code == 201
        post_id = created.json()["post"]["id"]
        event = _recv_type(ws, "feed.post.created")
        assert event["post"]["id"] == post_id

        first_like = client.post(
            f"/api/feed/posts/{post_id}/like", headers=fan["headers"]
        )
        assert first_like.status_code == 200
        assert first_like.json() == {
            "postId": post_id,
            "likeCount": 1,
            "likedByMe": True,
        }
        like_event = _recv_type(ws, "feed.like.updated")
        assert like_event["postId"] == post_id
        assert like_event["likeCount"] == 1
        assert like_event["actorType"] == "user"
        assert like_event["actorId"] == fan["user"]["id"]
        assert like_event["liked"] is True

        repeated_like = client.post(
            f"/api/feed/posts/{post_id}/like", headers=fan["headers"]
        )
        assert repeated_like.status_code == 200
        assert repeated_like.json()["likeCount"] == 1
        assert repeated_like.json()["likedByMe"] is True

        fan_detail = client.get(
            f"/api/feed/posts/{post_id}", headers=fan["headers"]
        ).json()
        assert fan_detail["post"]["likeCount"] == 1
        assert fan_detail["post"]["likedByMe"] is True
        author_detail = client.get(
            f"/api/feed/posts/{post_id}", headers=author["headers"]
        ).json()
        assert author_detail["post"]["likedByMe"] is False

        other_like = client.post(
            f"/api/feed/posts/{post_id}/like", headers=other["headers"]
        )
        assert other_like.json()["likeCount"] == 2
        _recv_type(ws, "feed.like.updated")

        unlike = client.delete(
            f"/api/feed/posts/{post_id}/like", headers=fan["headers"]
        )
        assert unlike.status_code == 200
        assert unlike.json() == {
            "postId": post_id,
            "likeCount": 1,
            "likedByMe": False,
        }
        unlike_event = _recv_type(ws, "feed.like.updated")
        assert unlike_event["liked"] is False
        assert unlike_event["likeCount"] == 1

        repeated_unlike = client.delete(
            f"/api/feed/posts/{post_id}/like", headers=fan["headers"]
        )
        assert repeated_unlike.json()["likeCount"] == 1

        missing = client.post(
            "/api/feed/posts/00000000-0000-0000-0000-000000000000/like",
            headers=fan["headers"],
        )
        assert missing.status_code == 404


def test_feed_replies_delete_permissions_and_ws_broadcast(
    client: Any,
    admin_headers: dict[str, str],
    make_user: Any,
) -> None:
    author = make_user("reply-author")
    commenter = make_user("reply-commenter")
    bystander = make_user("reply-bystander")

    upload = client.post(
        "/api/uploads",
        headers={**author["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "post.png"},
        content=b"feed-reply-image",
    ).json()["upload"]

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": author["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        post_resp = client.post(
            "/api/feed/posts",
            headers=author["headers"],
            json={
                "content": "配图动态 #摄影",
                "uploadIds": [upload["id"]],
            },
        )
        assert post_resp.status_code == 201
        post_id = post_resp.json()["post"]["id"]
        _recv_type(ws, "feed.post.created")

        top_resp = client.post(
            f"/api/feed/posts/{post_id}/replies",
            headers=commenter["headers"],
            json={"content": "第三首太好听了！"},
        )
        assert top_resp.status_code == 201, top_resp.text
        top_reply = top_resp.json()["reply"]
        assert top_reply["postId"] == post_id
        assert top_reply["parentReplyId"] is None
        assert top_reply["authorType"] == "user"
        reply_event = _recv_type(ws, "feed.reply.created")
        assert reply_event["postId"] == post_id
        assert reply_event["reply"]["id"] == top_reply["id"]

        nested_resp = client.post(
            f"/api/feed/posts/{post_id}/replies",
            headers=author["headers"],
            json={
                "content": "同感，单曲循环了",
                "parentReplyId": top_reply["id"],
            },
        )
        assert nested_resp.status_code == 201
        nested_reply = nested_resp.json()["reply"]
        assert nested_reply["parentReplyId"] == top_reply["id"]
        _recv_type(ws, "feed.reply.created")

        detail = client.get(
            f"/api/feed/posts/{post_id}", headers=bystander["headers"]
        ).json()
        assert detail["post"]["replyCount"] == 2
        assert detail["post"]["lastReplyAt"] is not None
        assert [reply["id"] for reply in detail["replies"]] == [
            top_reply["id"],
            nested_reply["id"],
        ]

        after_replies = client.get(
            f"/api/feed/posts/{post_id}/replies",
            headers=bystander["headers"],
            params={"after": top_reply["createdAt"]},
        ).json()
        assert [reply["id"] for reply in after_replies["replies"]] == [
            nested_reply["id"]
        ]

        forbidden_reply_delete = client.delete(
            f"/api/feed/replies/{nested_reply['id']}",
            headers=commenter["headers"],
        )
        assert forbidden_reply_delete.status_code == 403

        deleted_reply = client.delete(
            f"/api/feed/replies/{nested_reply['id']}",
            headers=author["headers"],
        )
        assert deleted_reply.status_code == 200
        assert deleted_reply.json() == {
            "replyId": nested_reply["id"],
            "deleted": True,
        }
        deleted_event = _recv_type(ws, "feed.item.deleted")
        assert deleted_event == {
            "type": "feed.item.deleted",
            "itemType": "reply",
            "postId": post_id,
            "replyId": nested_reply["id"],
        }

        after_reply_delete = client.get(
            f"/api/feed/posts/{post_id}", headers=author["headers"]
        ).json()
        assert after_reply_delete["post"]["replyCount"] == 1
        assert [reply["id"] for reply in after_reply_delete["replies"]] == [
            top_reply["id"]
        ]

        # Public media is readable by everyone until the post is deleted.
        assert (
            client.get(
                f"/api/media/{upload['id']}", headers=bystander["headers"]
            ).status_code
            == 200
        )

        forbidden_post_delete = client.delete(
            f"/api/feed/posts/{post_id}", headers=commenter["headers"]
        )
        assert forbidden_post_delete.status_code == 403

        deleted_post = client.delete(
            f"/api/feed/posts/{post_id}", headers=author["headers"]
        )
        assert deleted_post.status_code == 200
        assert deleted_post.json() == {"postId": post_id, "deleted": True}
        post_deleted_event = _recv_type(ws, "feed.item.deleted")
        assert post_deleted_event == {
            "type": "feed.item.deleted",
            "itemType": "post",
            "postId": post_id,
            "replyId": None,
        }
        assert (
            client.get(
                f"/api/feed/posts/{post_id}", headers=bystander["headers"]
            ).status_code
            == 404
        )
        assert all(
            post["id"] != post_id
            for post in client.get(
                "/api/feed/posts", headers=bystander["headers"]
            ).json()["posts"]
        )
        revoked = client.get(
            f"/api/media/{upload['id']}", headers=bystander["headers"]
        )
        assert revoked.status_code in {403, 404}

    # Global admin can delete another user's post and comment.
    other_post = client.post(
        "/api/feed/posts",
        headers=commenter["headers"],
        json={"content": "管理员可以删除"},
    ).json()["post"]
    comment = client.post(
        f"/api/feed/posts/{other_post['id']}/replies",
        headers=author["headers"],
        json={"content": "我来评论"},
    ).json()["reply"]
    admin_delete_reply = client.delete(
        f"/api/feed/replies/{comment['id']}", headers=admin_headers
    )
    assert admin_delete_reply.status_code == 200
    admin_delete_post = client.delete(
        f"/api/feed/posts/{other_post['id']}", headers=admin_headers
    )
    assert admin_delete_post.status_code == 200
