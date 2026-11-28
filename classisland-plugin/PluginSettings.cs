using System.Globalization;
using System.Text.Encodings.Web;
using System.Text.Json;

namespace ClassDesktopManagerBridge;

/// <summary>
/// 插件设置数据，持久化在 <c>PluginConfigFolder/settings.json</c>。
/// </summary>
public sealed class PluginSettingsData
{
    /// <summary>不启用课程归档的科目名。</summary>
    public List<string> ExcludedSubjects { get; set; } = new();

    /// <summary>自动一键归档时间，格式 HH:mm；空字符串表示关闭。</summary>
    public string AutoArchiveTime { get; set; } = "";
}

/// <summary>
/// 插件设置的读写仓库。设置页写入，<see cref="LessonBridgeService"/> 读取并写进快照。
/// </summary>
public static class PluginSettingsStore
{
    private const string FileName = "settings.json";

    private static readonly object Sync = new();
    private static readonly JsonSerializerOptions JsonOptions = new()
    {
        WriteIndented = true,
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        PropertyNameCaseInsensitive = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    private static string _filePath = "";
    private static PluginSettingsData _settings = new();

    /// <summary>设置被保存后触发。参数为保存后的设置数据。</summary>
    public static event EventHandler<PluginSettingsData>? Changed;

    public static string FilePath
    {
        get
        {
            lock (Sync)
            {
                return _filePath;
            }
        }
    }

    /// <summary>
    /// 在插件初始化时调用，指定插件的配置目录并载入已保存的设置。
    /// </summary>
    public static void Initialize(string configFolder)
    {
        if (string.IsNullOrWhiteSpace(configFolder))
        {
            return;
        }

        lock (Sync)
        {
            _filePath = Path.Combine(configFolder, FileName);
            _settings = LoadUnsafe(_filePath);
        }
    }

    /// <summary>取当前设置的一份只读副本。</summary>
    public static PluginSettingsData Snapshot()
    {
        lock (Sync)
        {
            return new PluginSettingsData
            {
                ExcludedSubjects = _settings.ExcludedSubjects.ToList(),
                AutoArchiveTime = _settings.AutoArchiveTime,
            };
        }
    }

    /// <summary>取当前快照要写出的科目名数组。</summary>
    public static string[] SnapshotExcludedSubjects()
    {
        lock (Sync)
        {
            return _settings.ExcludedSubjects.ToArray();
        }
    }

    /// <summary>取当前快照要写出的自动归档时间（空字符串表示关闭）。</summary>
    public static string SnapshotAutoArchiveTime()
    {
        lock (Sync)
        {
            return _settings.AutoArchiveTime;
        }
    }

    /// <summary>保存设置到磁盘并通知订阅者。失败时抛出异常，由调用方提示。</summary>
    public static void Save(PluginSettingsData data)
    {
        var normalized = Normalize(data);

        lock (Sync)
        {
            if (string.IsNullOrEmpty(_filePath))
            {
                throw new InvalidOperationException("插件设置目录尚未初始化。");
            }

            Directory.CreateDirectory(Path.GetDirectoryName(_filePath)!);
            var json = JsonSerializer.Serialize(normalized, JsonOptions);
            var tmp = _filePath + ".tmp";
            File.WriteAllText(tmp, json);
            File.Move(tmp, _filePath, true);
            _settings = normalized;
        }

        Changed?.Invoke(null, Snapshot());
    }

    /// <summary>把时间字符串规范成 HH:mm；空或非法时返回空字符串。</summary>
    public static string NormalizeTime(string? value)
    {
        var text = (value ?? "").Trim();
        if (text.Length == 0)
        {
            return "";
        }

        string[] formats = { "HH:mm", "H:mm" };
        if (TimeOnly.TryParseExact(text, formats, CultureInfo.InvariantCulture,
                DateTimeStyles.None, out var time))
        {
            return time.ToString("HH:mm", CultureInfo.InvariantCulture);
        }

        return "";
    }

    /// <summary>时间字符串是否合法（空字符串视为合法，即关闭）。</summary>
    public static bool IsValidTime(string? value)
    {
        var text = (value ?? "").Trim();
        return text.Length == 0 || NormalizeTime(text).Length > 0;
    }

    private static PluginSettingsData Normalize(PluginSettingsData? data)
    {
        var result = new PluginSettingsData();
        if (data is null)
        {
            return result;
        }

        result.ExcludedSubjects = (data.ExcludedSubjects ?? new List<string>())
            .Select(x => (x ?? "").Trim())
            .Where(x => x.Length > 0)
            .Distinct(StringComparer.Ordinal)
            .ToList();
        result.AutoArchiveTime = NormalizeTime(data.AutoArchiveTime);
        return result;
    }

    private static PluginSettingsData LoadUnsafe(string path)
    {
        try
        {
            if (!File.Exists(path))
            {
                return new PluginSettingsData();
            }

            var json = File.ReadAllText(path);
            return Normalize(JsonSerializer.Deserialize<PluginSettingsData>(json, JsonOptions));
        }
        catch
        {
            // 设置文件损坏时退回到默认设置，不影响插件启动。
            return new PluginSettingsData();
        }
    }
}
