"""Рейтинг участника: за опубликованные посты, комментарии и полученные лайки.

Пересчитывается целиком (это несколько COUNT) после публикации, удаления, скрытия и каждого лайка,
и хранится в Profile.rating — по нему сортируются блоги и «Активные участники».
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Sum

from .models import Like, Post, PostComment, Profile, Status

POINTS_POST = 5
POINTS_COMMENT = 2
POINTS_LIKE = 1


@dataclass
class Breakdown:
    posts: int
    comments: int
    likes: int
    replies: int

    @property
    def total(self) -> int:
        return self.posts * POINTS_POST + self.comments * POINTS_COMMENT + self.likes * POINTS_LIKE


def breakdown(user) -> Breakdown:
    posts = Post.objects.filter(author=user, status=Status.APPROVED)
    comments = PostComment.objects.filter(author=user, status=Status.APPROVED)
    # Свои лайки себе не считаем.
    likes = (Like.objects.filter(post__in=posts).exclude(user=user).count()
             + Like.objects.filter(comment__in=comments).exclude(user=user).count())
    replies = PostComment.objects.filter(post__in=posts, status=Status.APPROVED).exclude(author=user).count()
    return Breakdown(posts=posts.count(), comments=comments.count(), likes=likes, replies=replies)


def recalc(user) -> int:
    profile = Profile.objects.filter(user=user).first()
    if profile is None:
        return 0
    profile.rating = breakdown(user).total
    profile.save(update_fields=["rating"])
    return profile.rating


def place(profile: Profile) -> int:
    """Место в рейтинге среди людей (боты не соревнуются)."""
    return Profile.objects.filter(is_bot=False, rating__gt=profile.rating).count() + 1


def total_likes(user) -> int:
    return (Post.objects.filter(author=user, status=Status.APPROVED).aggregate(n=Sum("likes_count"))["n"] or 0) + \
        (PostComment.objects.filter(author=user, status=Status.APPROVED).aggregate(n=Sum("likes_count"))["n"] or 0)
