using ClassIsland.Core.Abstractions;
using ClassIsland.Core.Attributes;
using ClassIsland.Core.Extensions.Registry;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;

namespace ClassDesktopManagerBridge;

/// <summary>
/// classDesktopManager 课程联动插件入口。
/// </summary>
[PluginEntrance]
public class Plugin : PluginBase
{
    public override void Initialize(HostBuilderContext context, IServiceCollection services)
    {
        PluginSettingsStore.Initialize(PluginConfigFolder);
        services.AddSettingsPage<PluginSettingsPage>();
        services.AddHostedService<LessonBridgeService>();
    }
}
