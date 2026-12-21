# Website

## Phpmyadmin

* 版本：5.2.3（2026年12月16日由 apt 版 5.2.1 升级）
* 访问地址：<https://jaccoon.top/phpmyadmin/>
* 安装目录：/usr/share/phpmyadmin，配置目录 /etc/phpmyadmin
* Apache 配置：/etc/apache2/conf-enabled/phpmyadmin.conf
* 站点配置：/etc/apache2/sites-enabled/phpmyadmin.conf

### 修复 autoload 报错

2026年12月16日，访问 phpMyAdmin 返回 500，错误日志如下。

```text
PHP Fatal error: Uncaught Error: Failed opening required 'Symfony/Component/ExpressionLanguage/autoload.php' (include_path='.') in /usr/share/php/PhpMyAdmin/MoTranslator/autoload.php:4
```

原因：phpMyAdmin 5.2.1 的 autoload 使用相对路径加载 /usr/share/php 下的 Symfony 组件，而 conf-enabled/phpmyadmin.conf 保留了旧版 Debian 配置 `php_value include_path .`（第 17、30 行），同时 Apache 的 php.ini 未启用 include_path。

解决：

```bash
# 为 Apache SAPI 全局启用共享 PHP 库路径
echo 'include_path = ".:/usr/share/php"' | sudo tee /etc/php/8.3/apache2/conf.d/99-include-path.ini

# 修正 phpMyAdmin 目录级 include_path 覆盖
sudo sed -i 's|php_value include_path \.|php_value include_path .:/usr/share/php|g' /etc/apache2/conf-enabled/phpmyadmin.conf

# 重新加载 Apache
sudo systemctl reload apache2
```

验证：<https://jaccoon.top/phpmyadmin/> 返回 200，登录页正常显示。原配置已备份为 phpmyadmin.conf.bak。

### 升级（Upgrade）

2026年12月16日，将 phpMyAdmin 由 apt 版 5.2.1 升级到官方最新稳定版 5.2.3（官方 5.2 系列为当前稳定分支，6.0 仅为每日快照）。

```bash
# 备份旧版本
sudo tar -czf ~/upgrade-backup/<timestamp>/phpmyadmin-5.2.1.tar.gz -C /usr/share phpmyadmin

# 下载并解压官方安装包
curl -sSLO https://files.phpmyadmin.net/phpMyAdmin/5.2.3/phpMyAdmin-5.2.3-all-languages.tar.gz
sudo tar -xzf phpMyAdmin-5.2.3-all-languages.tar.gz -C /tmp

# 替换安装目录，并复用 /etc/phpmyadmin 下的配置
sudo mv /usr/share/phpmyadmin /usr/share/phpmyadmin-5.2.1.dpkg
sudo mv /tmp/phpMyAdmin-5.2.3-all-languages /usr/share/phpmyadmin
sudo ln -s /etc/phpmyadmin/config.inc.php /usr/share/phpmyadmin/config.inc.php
sudo chown -R root:www-data /usr/share/phpmyadmin
```

说明：Debian 仓库仍停留在 5.2.1，故改用官方 tar 包安装，vendor 依赖随包提供；旧目录保留为 /usr/share/phpmyadmin-5.2.1.dpkg 以便回滚。验证：<https://jaccoon.top/phpmyadmin/> 返回 200，页面含 5.2.3 版本信息。

## Mediawiki

* 版本：1.46.5（2026年12月16日由 1.43.0 升级）
* 访问地址：<https://jaccoon.top/mediawiki/>
* 安装目录：/var/lib/mediawiki-1.46.5，软链接 /var/www/html/mediawiki
* 配置文件：/var/lib/mediawiki-1.46.5/LocalSettings.php

### 修复访问跳转

2026年12月16日，访问 <https://jaccoon.top/mediawiki/> 会被 301 跳转到 <http://jaccoon.art/mediawiki/index.php/Main_Page>，而 jaccoon.art 无公网 DNS 记录，导致新域名下无法直接访问。

原因：LocalSettings.php 中 `$wgServer = "http://jaccoon.art";`，MediaWiki 生成链接时使用该地址。

解决：将服务器地址改为新域名，并强制 HTTPS。

```php
$wgServer = "https://jaccoon.top";
$wgForceHTTPS = true;
```

验证：<https://jaccoon.top/mediawiki/> 返回 200，最终地址为 <https://jaccoon.top/mediawiki/index.php/Main_Page>，页面链接全部为 https；<http://jaccoon.art/mediawiki> 自动 302 到新地址。原配置已备份为 LocalSettings.php.bak。

### 升级（Upgrade）

2026年12月16日，将 MediaWiki 由 1.43.0 升级到 1.46.5（最新稳定版为 1.47.1，按需求选择次新稳定版）。1.46 要求 PHP 8.3+ 与 MySQL 5.7+，当前 PHP 8.3.6、MySQL 5.7.42 满足要求。

```bash
# 备份数据库与配置
MYSQL_PWD=<password> mysqldump -u root mediawiki | gzip > ~/upgrade-backup/<timestamp>/mediawiki-1.43.0.sql.gz
sudo cp -a /var/lib/mediawiki-1.43.0/LocalSettings.php ~/upgrade-backup/<timestamp>/

# 下载并解压官方安装包
curl -sSLO https://releases.wikimedia.org/mediawiki/1.46/mediawiki-1.46.5.tar.gz
sudo tar -xzf mediawiki-1.46.5.tar.gz -C /var/lib

# 迁移配置与附件
sudo cp -a /var/lib/mediawiki-1.43.0/LocalSettings.php /var/lib/mediawiki-1.46.5/
sudo cp -a /var/lib/mediawiki-1.43.0/images/. /var/lib/mediawiki-1.46.5/images/
sudo chown -R www-data:www-data /var/lib/mediawiki-1.46.5/images

# 切换软链接
sudo ln -sfn /var/lib/mediawiki-1.46.5 /var/www/html/mediawiki

# 1.46 起 CodeMirror 已并入 WikiEditor，移除旧的扩展加载
sudo sed -i "/CodeMirror/d" /var/lib/mediawiki-1.46.5/LocalSettings.php

# 执行数据库结构升级
cd /var/lib/mediawiki-1.46.5 && sudo -u www-data php maintenance/run.php update --quick
```

验证：<https://jaccoon.top/mediawiki/> 返回 200，页面 generator 为 MediaWiki 1.46.5，Special:Version 显示 1.46.5，首页与词条页面正常。旧目录 /var/lib/mediawiki-1.43.0 保留，回滚只需恢复软链接并导入数据库备份。

## WordPress

* 版本：6.8.3，安装目录 /usr/share/wordpress，软链接 /var/www/html/wordpress
* 配置文件：/etc/wordpress/config-${host}.php，按 HTTP Host 头自动匹配
* 数据库：wordpress，关键配置为 wp_options 表中的 siteurl 与 home
* 迁移脚本：[update_wordpress_domain.py](website/update_wordpress_domain.py)

### 域名迁移（Domain Migration）

2026年12月16日，将域名由 jaccoon.art 更新为 jaccoon.top，执行脚本：

```powershell
python 60_ai/website/update_wordpress_domain.py
```

脚本通过 ssh <ubuntu@jaccoon.art> 连接服务器，依次执行以下步骤。

1. 备份数据库与配置文件至 ~/website-backup/<timestamp>/
2. 复制 config-jaccoon.art.php 为 config-jaccoon.top.php
3. 更新 wp_options 与 wp_posts 中的旧域名
4. 重启 apache2
5. 验证 <http://jaccoon.top/wordpress> 返回 200

关键命令如下。

```bash
# Step 1: Backup database and host config
mysqldump -u wordpress --single-transaction --no-tablespaces wordpress \
  | gzip > ~/website-backup/<timestamp>/wordpress.sql.gz
sudo cp -a /etc/wordpress/config-jaccoon.art.php ~/website-backup/<timestamp>/

# Step 2: Add the config file for the new domain
sudo cp -a /etc/wordpress/config-jaccoon.art.php /etc/wordpress/config-jaccoon.top.php

# Step 3: Replace the old domain in the database
UPDATE `wp_options` SET `option_value` = REPLACE(`option_value`, 'jaccoon.art', 'jaccoon.top') WHERE `option_value` LIKE '%jaccoon.art%';
UPDATE `wp_posts` SET `post_content` = REPLACE(`post_content`, 'jaccoon.art', 'jaccoon.top') WHERE `post_content` LIKE '%jaccoon.art%';
UPDATE `wp_posts` SET `guid` = REPLACE(`guid`, 'jaccoon.art', 'jaccoon.top') WHERE `guid` LIKE '%jaccoon.art%';

# Step 4: Restart Apache
sudo systemctl restart apache2

# Step 5: Verify the new domain
curl -s -o /dev/null -w '%{http_code}' -H 'Host: jaccoon.top' http://127.0.0.1/wordpress/
```

迁移结果：wp_options 8 行、wp_posts 中 post_content 1315 行与 guid 3866 行完成替换，siteurl 与 home 更新为 <http://jaccoon.top/wordpress>。

## HTTPS

2026年12月16日，将站点由 HTTP 升级为 HTTPS，使用 Let's Encrypt 免费证书。

* 证书域名：<https://jaccoon.top>、<https://www.jaccoon.top>，90 天有效，由 certbot.timer 自动续期
* 证书路径：/etc/letsencrypt/live/jaccoon.top/
* 配置文件：000-default.conf（80 端口，仅对 jaccoon.top 跳转）与 000-default-ssl.conf（443 端口）

申请证书：

```bash
sudo apt-get install -y certbot python3-certbot-apache
sudo certbot --apache -d jaccoon.top -d www.jaccoon.top --redirect
```

说明：jaccoon.art 仅存在于本地 hosts 文件，无公网 DNS 记录，无法签发证书，因此站点的公网访问统一使用 jaccoon.top（MediaWiki 的 $wgServer 也指向 <https://jaccoon.top>，见 Mediawiki 小节）；原 vhost 缺少 ServerName 会使 certbot 判定歧义，改用如下手工配置。

```apache
<IfModule mod_ssl.c>
<VirtualHost *:443>
    ServerName jaccoon.top
    ServerAlias www.jaccoon.top
    DocumentRoot /var/www/html
    SSLEngine on
    SSLCertificateFile /etc/letsencrypt/live/jaccoon.top/fullchain.pem
    SSLCertificateKeyFile /etc/letsencrypt/live/jaccoon.top/privkey.pem
    SSLProtocol all -SSLv3 -TLSv1 -TLSv1.1
</VirtualHost>
</IfModule>
```

更新 WordPress 数据库中的站点地址：

```sql
UPDATE `wp_options` SET `option_value` = REPLACE(`option_value`, 'http://jaccoon.top', 'https://jaccoon.top') WHERE `option_value` LIKE '%http://jaccoon.top%';
UPDATE `wp_posts` SET `post_content` = REPLACE(`post_content`, 'http://jaccoon.top', 'https://jaccoon.top') WHERE `post_content` LIKE '%http://jaccoon.top%';
UPDATE `wp_posts` SET `guid` = REPLACE(`guid`, 'http://jaccoon.top', 'https://jaccoon.top') WHERE `guid` LIKE '%http://jaccoon.top%';
```

验证：

```bash
curl -I http://jaccoon.top/wordpress/    # 301 -> https://jaccoon.top/wordpress/
curl -I https://jaccoon.top/wordpress/   # 200
sudo certbot renew --dry-run             # 续期演练成功
```

验证结果：<https://jaccoon.top/wordpress> 返回 200，首页 165 处链接全部为 https，旧地址 301 跳转，www 跳转主域名，证书续期演练成功。

## References

* [Mediawiki](https://jaccoon.top/mediawiki)
* [WordPress](https://jaccoon.top/wordpress)
