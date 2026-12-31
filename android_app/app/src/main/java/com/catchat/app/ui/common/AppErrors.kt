package com.catchat.app.ui.common

import android.content.Context
import com.catchat.app.data.remote.ApiException
import java.io.IOException
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException

fun localizedApiErrorMessage(
    languageTag: String,
    error: Throwable
): String {
    val lang = AppLanguage.fromTag(languageTag)
    val apiError = error as? ApiException
    val code = apiError?.code?.trim()?.uppercase().orEmpty()
    val mapped = when (code) {
        "INVALID_CREDENTIALS" -> when (lang) {
            AppLanguage.ZH_CN -> "用户名或密码错误"
            AppLanguage.ZH_TW -> "使用者名稱或密碼錯誤"
            AppLanguage.EN -> "Incorrect username or password"
        }
        "UNAUTHORIZED" -> when (lang) {
            AppLanguage.ZH_CN -> "登录已过期，请重新登录"
            AppLanguage.ZH_TW -> "登入已過期，請重新登入"
            AppLanguage.EN -> "Session expired, please sign in again"
        }
        "FORBIDDEN" -> when (lang) {
            AppLanguage.ZH_CN -> "没有权限执行此操作"
            AppLanguage.ZH_TW -> "沒有權限執行此操作"
            AppLanguage.EN -> "You don't have permission to do that"
        }
        "NOT_FOUND" -> when (lang) {
            AppLanguage.ZH_CN -> "请求的内容不存在"
            AppLanguage.ZH_TW -> "找不到請求的內容"
            AppLanguage.EN -> "The requested item was not found"
        }
        "CONFLICT" -> when (lang) {
            AppLanguage.ZH_CN -> "操作冲突，请刷新后重试"
            AppLanguage.ZH_TW -> "操作衝突，請重新整理後再試"
            AppLanguage.EN -> "Conflict, please refresh and try again"
        }
        "VALIDATION_ERROR" -> when (lang) {
            AppLanguage.ZH_CN -> "输入内容有误，请检查后重试"
            AppLanguage.ZH_TW -> "輸入內容有誤，請檢查後重試"
            AppLanguage.EN -> "Invalid input, please check and try again"
        }
        "RATE_LIMITED" -> when (lang) {
            AppLanguage.ZH_CN -> "操作过于频繁，请稍后再试"
            AppLanguage.ZH_TW -> "操作過於頻繁，請稍後再試"
            AppLanguage.EN -> "Too many requests, please try again later"
        }
        "EMERGENCY_BREAKER" -> when (lang) {
            AppLanguage.ZH_CN -> "群聊已触发防刷屏保护，请稍后再试"
            AppLanguage.ZH_TW -> "群聊已觸發防洗版保護，請稍後再試"
            AppLanguage.EN -> "Group chat safety limit reached, please try again later"
        }
        "RUNTIME_OFFLINE" -> when (lang) {
            AppLanguage.ZH_CN -> "运行时离线，请确认服务已启动"
            AppLanguage.ZH_TW -> "執行環境離線，請確認服務已啟動"
            AppLanguage.EN -> "Runtime is offline, please check the service"
        }
        "AMBIGUOUS_TARGET" -> when (lang) {
            AppLanguage.ZH_CN -> "无法确定目标，请更具体地指定"
            AppLanguage.ZH_TW -> "無法確定目標，請更具體指定"
            AppLanguage.EN -> "Ambiguous target, please be more specific"
        }
        "WORLD_CHAT_ARCHIVED" -> when (lang) {
            AppLanguage.ZH_CN -> "现场临时群已归档，无法继续发送消息"
            AppLanguage.ZH_TW -> "現場臨時群已封存，無法繼續傳送訊息"
            AppLanguage.EN -> "This onsite chat has been archived and can no longer receive messages"
        }
        "WORLD_CHAT_MANAGED_BY_ENGINE" -> when (lang) {
            AppLanguage.ZH_CN -> "现场临时群由世界状态自动管理"
            AppLanguage.ZH_TW -> "現場臨時群由世界狀態自動管理"
            AppLanguage.EN -> "Onsite chats are managed automatically by world state"
        }
        else -> null
    }
    if (mapped != null) return mapped

    val message = error.message?.trim().orEmpty()
    val lower = message.lowercase()
    if (
        error is SocketTimeoutException ||
        error is java.util.concurrent.TimeoutException ||
        "timeout" in lower ||
        "timed out" in lower
    ) {
        return when (lang) {
            AppLanguage.ZH_CN -> "网络连接超时，请检查网络后重试"
            AppLanguage.ZH_TW -> "網路連線逾時，請檢查網路後重試"
            AppLanguage.EN -> "Connection timed out. Check your network and try again"
        }
    }
    if (
        error is UnknownHostException ||
        error is ConnectException ||
        error is IOException ||
        "failed to connect" in lower ||
        "unable to resolve host" in lower ||
        "network" in lower
    ) {
        return when (lang) {
            AppLanguage.ZH_CN -> "网络异常，请检查服务器地址与网络连接"
            AppLanguage.ZH_TW -> "網路異常，請檢查伺服器位址與網路連線"
            AppLanguage.EN -> "Network error. Check the server address and connection"
        }
    }
    if (message.isNotBlank()) return message
    return when (lang) {
        AppLanguage.ZH_CN -> "请求失败，请稍后重试"
        AppLanguage.ZH_TW -> "請求失敗，請稍後重試"
        AppLanguage.EN -> "Request failed. Please try again later"
    }
}

fun localizedApiErrorMessage(
    context: Context,
    error: Throwable
): String = localizedApiErrorMessage(languageTagFor(context), error)
