-- Executed only on a fresh MySQL volume (docker-entrypoint-initdb.d).
-- Integration tests use real MySQL with TEST_DATABASE_URL defaulting to this
-- database and the application user from MYSQL_USER/MYSQL_PASSWORD.
CREATE DATABASE IF NOT EXISTS `media_review_test`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
GRANT ALL PRIVILEGES ON `media_review_test`.* TO 'media'@'%';
FLUSH PRIVILEGES;
