-- =====================================================================
-- ServerWorld Migration 001: Structured Question & Option Content Support
-- Backward-compatible migration (MySQL 5.7+ / 8.0+ / MariaDB)
-- Run a backup before executing: mysqldump -u root serverworld_exam > backup.sql
-- =====================================================================

USE `serverworld_exam`;

ALTER TABLE `questions`
  ADD COLUMN IF NOT EXISTS `subject` VARCHAR(100) DEFAULT NULL AFTER `topic`,
  ADD COLUMN IF NOT EXISTS `passage` TEXT DEFAULT NULL AFTER `subject`,
  ADD COLUMN IF NOT EXISTS `image_url` MEDIUMTEXT DEFAULT NULL AFTER `passage`,
  ADD COLUMN IF NOT EXISTS `content_blocks` LONGTEXT DEFAULT NULL COMMENT 'JSON array of TEXT/MATH/CHEMISTRY/IMAGE/SVG/TABLE blocks' AFTER `image_url`,
  ADD COLUMN IF NOT EXISTS `options_structured` LONGTEXT DEFAULT NULL COMMENT 'JSON array of 4 structured option block arrays' AFTER `content_blocks`,
  ADD COLUMN IF NOT EXISTS `review_status` ENUM('verified', 'needs_review', 'flagged') NOT NULL DEFAULT 'verified' AFTER `options_structured`;
