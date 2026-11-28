using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using ClassIsland.Core.Abstractions.Controls;
using ClassIsland.Core.Abstractions.Services;
using ClassIsland.Core.Attributes;
using ClassIsland.Core.Enums.SettingsWindow;
using ClassIsland.Shared;

namespace ClassDesktopManagerBridge;

/// <summary>
/// 「classDesktopManager 课程联动」插件设置页。
/// 用官方 <see cref="SettingsPageBase"/> + <see cref="SettingsPageInfoAttribute"/> 机制注册，
/// 界面用代码构建，避免插件需要额外的 XAML 编译资源。
/// </summary>
[SettingsPageInfo(
    "olykin.classdesktopmanager.settings",
    "classDesktopManager 课程联动",
    "\ue8b7",
    "\ue8b7",
    SettingsPageCategory.External)]
public class PluginSettingsPage : SettingsPageBase
{
    private readonly WrapPanel _subjectsPanel = new() { Orientation = Orientation.Horizontal };
    private readonly TextBox _timeBox = new()
    {
        Width = 220,
        Watermark = "例如 16:30，留空表示关闭",
        HorizontalAlignment = HorizontalAlignment.Left,
    };
    private readonly TextBlock _statusText = new()
    {
        TextWrapping = TextWrapping.Wrap,
        IsVisible = false,
    };
    private readonly Dictionary<string, CheckBox> _subjectBoxes = new(StringComparer.Ordinal);

    public PluginSettingsPage()
    {
        Content = BuildContent();
        ReloadFromSettings();
    }

    private Control BuildContent()
    {
        var panel = new StackPanel
        {
            Margin = new Thickness(28, 24, 28, 32),
            Spacing = 10,
            MaxWidth = 760,
            HorizontalAlignment = HorizontalAlignment.Left,
        };

        panel.Children.Add(Muted(
            "这里的两项设置会随课程状态写入 %APPDATA%\\classDesktopManager\\classisland.json，" +
            "由 classDesktopManager 读取后决定是否跳过自动归档、以及每天的自动一键归档时间。"));

        panel.Children.Add(SectionTitle("不启用课程归档的课程"));
        panel.Children.Add(Muted(
            "勾选后，这些科目上课时插件会在快照的 excludedSubjects 里列出它们，" +
            "classDesktopManager 不会把这些课的文件自动归档到对应科目文件夹。"));
        panel.Children.Add(_subjectsPanel);

        var refreshButton = new Button
        {
            Content = "刷新科目列表",
            HorizontalAlignment = HorizontalAlignment.Left,
            Margin = new Thickness(0, 4, 0, 0),
        };
        refreshButton.Click += (_, _) => RebuildSubjects();
        panel.Children.Add(refreshButton);

        panel.Children.Add(SectionTitle("自动一键归档时间"));
        panel.Children.Add(Muted(
            "每天到这个时间点，classDesktopManager 可以执行一次一键归档。" +
            "格式为 HH:mm（24 小时制），留空表示关闭。"));
        panel.Children.Add(_timeBox);

        var saveButton = new Button
        {
            Content = "保存设置",
            HorizontalAlignment = HorizontalAlignment.Left,
            Margin = new Thickness(0, 10, 0, 0),
        };
        saveButton.Click += (_, _) => SaveFromUi();
        panel.Children.Add(saveButton);
        panel.Children.Add(_statusText);

        var pathText = PluginSettingsStore.FilePath;
        if (!string.IsNullOrEmpty(pathText))
        {
            panel.Children.Add(new TextBlock
            {
                Text = "设置保存在：" + pathText,
                FontSize = 12,
                Opacity = 0.6,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 12, 0, 0),
            });
        }

        return new ScrollViewer
        {
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
            Content = panel,
        };
    }

    private void ReloadFromSettings()
    {
        var settings = PluginSettingsStore.Snapshot();
        _timeBox.Text = settings.AutoArchiveTime;
        RebuildSubjects(settings.ExcludedSubjects);
    }

    /// <summary>按当前档案里的科目重建多选列表，同时保留已勾选但档案里暂时没有的科目。</summary>
    private void RebuildSubjects(IReadOnlyCollection<string>? selected = null)
    {
        var checkedNames = selected is not null
            ? new HashSet<string>(selected, StringComparer.Ordinal)
            : new HashSet<string>(
                _subjectBoxes.Where(x => x.Value.IsChecked == true).Select(x => x.Key),
                StringComparer.Ordinal);

        _subjectsPanel.Children.Clear();
        _subjectBoxes.Clear();

        var names = new List<string>();
        var profile = IAppHost.TryGetService<IProfileService>();
        var subjects = profile?.Profile?.Subjects;
        if (subjects is not null)
        {
            foreach (var subject in subjects.Values)
            {
                var name = (subject?.Name ?? "").Trim();
                if (name.Length > 0 && !name.Contains("???"))
                {
                    names.Add(name);
                }
            }
        }

        // 已保存但当前档案里没有的科目也列出来，避免设置丢失。
        names.AddRange(checkedNames);
        names = names.Distinct(StringComparer.Ordinal).OrderBy(x => x, StringComparer.CurrentCulture).ToList();

        if (names.Count == 0)
        {
            _subjectsPanel.Children.Add(Muted("当前档案里还没有科目。"));
            return;
        }

        foreach (var name in names)
        {
            var box = new CheckBox
            {
                Content = name,
                IsChecked = checkedNames.Contains(name),
                Margin = new Thickness(0, 2, 18, 2),
            };
            _subjectBoxes[name] = box;
            _subjectsPanel.Children.Add(box);
        }
    }

    private void SaveFromUi()
    {
        var timeText = (_timeBox.Text ?? "").Trim();
        if (!PluginSettingsStore.IsValidTime(timeText))
        {
            ShowStatus("时间格式不正确，请使用 HH:mm，例如 16:30；留空表示关闭。", isError: true);
            return;
        }

        var data = new PluginSettingsData
        {
            ExcludedSubjects = _subjectBoxes.Where(x => x.Value.IsChecked == true)
                .Select(x => x.Key)
                .OrderBy(x => x, StringComparer.CurrentCulture)
                .ToList(),
            AutoArchiveTime = PluginSettingsStore.NormalizeTime(timeText),
        };

        try
        {
            PluginSettingsStore.Save(data);
            _timeBox.Text = data.AutoArchiveTime;
            ShowStatus("已保存。课程快照会在几秒内更新。", isError: false);
        }
        catch (Exception ex)
        {
            ShowStatus("保存失败：" + ex.Message, isError: true);
        }
    }

    private void ShowStatus(string message, bool isError)
    {
        _statusText.Text = message;
        _statusText.Foreground = isError
            ? new SolidColorBrush(Color.Parse("#C42B1C"))
            : new SolidColorBrush(Color.Parse("#0F7B0F"));
        _statusText.IsVisible = true;
    }

    private static TextBlock SectionTitle(string text) => new()
    {
        Text = text,
        FontSize = 18,
        FontWeight = FontWeight.SemiBold,
        Margin = new Thickness(0, 14, 0, 0),
    };

    private static TextBlock Muted(string text) => new()
    {
        Text = text,
        TextWrapping = TextWrapping.Wrap,
        Opacity = 0.72,
        FontSize = 13,
    };
}
