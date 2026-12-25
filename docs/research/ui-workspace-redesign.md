# 创作者内容分析台界面改版调研

2026-11-17。改版把任务中心当作导入台，把作品页当作阅片台，把博主报告当作阅读页。三者用同一套暖纸色、朱红定位线和编辑式排版，保留各自在导入、对照证据和阅读长文上的信息密度。

从设计机构的公开案例观察结构与视觉取舍；从第二组公开页面观察样品、控件及可访问的结果页。MoMA 的分类入口和 The Public Domain Review 的媒介入口查看了切换后的结果；对只在浏览器中运行的交互，以下记录以公开界面、演示样品或官方说明可见的内容为限。

## 设计公司案例（10 家）

| 机构与案例 | 样品里关注的做法 | 本项目采用的取舍 |
| --- | --- | --- |
| [Work & Co · Virgin America](https://work.co/clients/virgin-america/) | 案例将订票集中在首屏的单一流程。 | 任务首屏让链接输入与创建按钮相邻，采集准备和检测收入次级展开区。 |
| [Instrument · Oura](https://www.instrument.com/work/oura-smart-ring) | 扩展区逐层展示产品细节。 | 正文先露出结论和主要引用，更多引用、验证方法及运行用量按需展开。 |
| [ustwo · The i Paper](https://ustwo.com/work/the-i-paper/) | 强动作区和安静的阅读区分开，标题和内容本身承担层级。 | 大标题使用中文衬线字，朱红集中给创建、选择和定位，正文保留成段阅读空间。 |
| [Clay · Slack Demo](https://clay.global/work/slack) | 横向演示让产品画面占主要空间，讲解贴着对应步骤。 | 导入区右边用自绘的三帧胶片讲清流程，证据入口靠近对应论点。 |
| [Metalab · Headspace](https://www.metalab.com/work/headspace) | 从面向练习的界面看单个时刻的画面与主动作。 | 本地导入提供一个明确的文件选择按钮；空作品页引导选择第一条作品。 |
| [Pentagram · Codecademy](https://www.pentagram.com/work/codecademy-1) | 站内表单、工具栏、内容模块使用一致的网格和组件。 | 平台切换、设置、表单和导出共用位置、线条、尺寸与焦点样式。 |
| [Ramotion · Ninox](https://www.ramotion.com/ninox-branding-ui-ux-design-and-web-design/) | 对照桌面产品前后稿，观察面向反复使用的版式与一致性。 | 任务历史使用固定列和细分隔线，能快速横向对照时间与状态。 |
| [Eleken · Data Streams](https://www.eleken.co/cases/data-streams) | 浏览页面把导航、对象筛选和选中对象的详情并置。 | 宽窗口下，作品目录、分析正文、原片材料并列；小窗口把目录移到上方。 |
| [Fantasy · Amper](https://fantasy.co/work/amper) | 创作工具把预览和主要控制放在主空间。 | 证据侧栏做成独立阅片器，将播放、选中引用和材料列表放在一起。 |
| [Bakken & Bæck · CoinTracker](https://bakkenbaeck.com/case/cointracker) | 通过专门的字体和视觉语言为常见的产品结构建立辨识度。 | 从短片分析本身提取胶片、定位线和取景框，并复用在任务与阅片页。 |

## 公开交互界面（12 个站点）

| 界面 | 查看对象 | 本项目采用的取舍 |
| --- | --- | --- |
| [Our World in Data · Life expectancy](https://ourworldindata.org/grapher/life-expectancy) | 独立数据页在图表附近交代来源、定义和数据处理方式。 | 博主报告先呈现样本口径和数量，再用实际分布展开；证据按钮靠近数据行。 |
| [OpenStreetMap · Directions](https://www.openstreetmap.org/directions) | 查询和路线栏留在一侧，地图仍是结果区。 | 搜索、目录与详情分区，切换材料时让当前作品和证据上下文留在窗口内。 |
| [Squoosh](https://squoosh.app/) | 入口按导入和示例组织，可使用公开样品进入图像比较。 | 网上素材和本地文件各自只露出适合的导入方式；说明放在操作附近。 |
| [MoMA · Collection](https://www.moma.org/collection/) | 搜索与类型入口；另查 [Software 分类结果](https://www.moma.org/collection/works/?classifications=39)。 | 作品标题和作者放在选择行；搜索无匹配时给专门反馈。 |
| [Observable Plot · Interactions](https://observablehq.com/plot/features/interactions) | 示例展示详情随指针定位，信息靠近被指向的对象。 | 点击时间引用时同步定位播放器和材料行，并保留明确的高亮。 |
| [The Met · Search the Collection](https://www.metmuseum.org/art/collection/search?showOnly=openAccess) | 当前条件可见，媒介和归类带结果计数。 | 任务状态筛选展示对应计数；材料筛选明确标出当前类型。 |
| [Adobe React Aria · ComboBox](https://react-aria.adobe.com/ComboBox) | 公开组件演示包含搜索、选项标签和键盘交互说明。 | 搜索与选择控件保留可读标签；聚焦样式明显，报告版本使用原生选择器。 |
| [The Public Domain Review · Collections](https://publicdomainreview.org/collections/) | 媒介切换与更多筛选独立；另查 [Film 筛选结果](https://publicdomainreview.org/collections/film/)。 | 材料按字幕、画面和文案分组；报告引用不受当前筛选限制。 |
| [National Gallery · Explore the collection](https://www.nationalgallery.org.uk/paintings/explore-the-collection) | 浏览、筛选和视图选项各有入口。 | 任务记录只把常用状态放出，登录、检测和本地设置按使用场景收纳。 |
| [Datawrapper · Charts](https://www.datawrapper.de/charts) | 按图表类型归类，同类样品可以前后切换。 | 博主报告同时给出实际计数和百分比；有来源时可继续点进作品证据。 |
| [The Pudding · Film Dialogue](https://pudding.cool/2017/03/film-dialogue/) | 文章按问题组织段落，读者可以搜索具体影片并看分布。 | 传播复盘按问题分段，将汇总结论和可核对的片段放在相邻位置。 |
| [Photopea · Workspace](https://www.photopea.com/learn/workspace) | 可展开的侧栏围绕画布，次级选项与当前工具相邻。 | 预览素材时始终保留证据控制，导出和来源资料收纳到标题旁。 |

## 界面核对

重点依次是：能否从首屏导入素材；能否从任务跳到对应博主报告；读到引文后能否快速找到原片。现有的抖音、微信视频号、本地视频范围继续分开，已有分析结果和导出字段沿用原来的数据来源。胶片图形为原创示意，不表示真实播放或留存走势。

截图用公开可说明的合成素材制作。界面回归见 0.1.17 合成 UI 检查，覆盖真实浏览器中的播放、时间定位、筛选后跳转与跨页材料定位；它不验证真实平台采集或模型分析质量。
