-- ServerWorld Examination Portal — MySQL 8.0 Schema
CREATE DATABASE IF NOT EXISTS serverworld_exam
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE serverworld_exam;

CREATE TABLE IF NOT EXISTS admin_settings (
  `key` VARCHAR(191) NOT NULL PRIMARY KEY,
  `value` LONGTEXT NOT NULL,
  updated_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS auth_rate_limits (
  scope_key VARCHAR(191) NOT NULL PRIMARY KEY,
  fail_count INT NOT NULL DEFAULT 0,
  window_started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS courses (
  id VARCHAR(191) NOT NULL PRIMARY KEY,
  name TEXT NOT NULL,
  stream TEXT NULL,
  color VARCHAR(64) NULL,
  icon VARCHAR(64) NULL,
  created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS enquiries (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name TEXT NOT NULL,
  organization TEXT NULL,
  phone VARCHAR(64) NOT NULL,
  email VARCHAR(191) NULL,
  service TEXT NULL,
  candidate_count VARCHAR(64) NULL,
  target_date VARCHAR(64) NULL,
  message TEXT NULL,
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS exams (
  id BIGINT NOT NULL PRIMARY KEY,
  title TEXT NOT NULL,
  category VARCHAR(191) NULL,
  test_type VARCHAR(32) NULL DEFAULT 'live',
  access_code VARCHAR(64) NULL,
  duration INT NULL DEFAULT 15,
  max_marks DECIMAL(10,2) NULL DEFAULT 100.00,
  result_visibility VARCHAR(32) NULL DEFAULT 'immediate',
  certificate_threshold INT NULL DEFAULT 85,
  single_attempt TINYINT(1) NULL DEFAULT 1,
  paper_type VARCHAR(32) NULL DEFAULT 'interactive',
  status VARCHAR(32) NULL DEFAULT 'LIVE',
  questions JSON NULL,
  created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_exams_status (status),
  INDEX idx_exams_access_code (access_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS profiles (
  id VARCHAR(191) NOT NULL PRIMARY KEY,
  name TEXT NOT NULL,
  roll VARCHAR(191) NOT NULL,
  username VARCHAR(191) NOT NULL,
  password TEXT NOT NULL,
  assigned_exam_title VARCHAR(255) NULL DEFAULT 'All Assessments',
  assigned_courses JSON NULL,
  photo LONGTEXT NULL,
  created VARCHAR(128) NULL,
  created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_profiles_roll (roll),
  INDEX idx_profiles_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS candidate_attempts (
  id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  attempt_token VARCHAR(191) NOT NULL UNIQUE,
  exam_id BIGINT NOT NULL,
  candidate_roll VARCHAR(191) NOT NULL,
  status VARCHAR(32) NOT NULL DEFAULT 'IN_PROGRESS',
  started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  submitted_at TIMESTAMP NULL DEFAULT NULL,
  expires_at TIMESTAMP NULL DEFAULT NULL,
  INDEX idx_attempts_exam_roll (exam_id, candidate_roll),
  CONSTRAINT fk_attempts_exam FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS results (
  id VARCHAR(191) NOT NULL PRIMARY KEY,
  attempt_id VARCHAR(191) NULL,
  name TEXT NOT NULL,
  roll VARCHAR(191) NOT NULL,
  exam_title TEXT NOT NULL,
  exam_id BIGINT NULL,
  access_code VARCHAR(64) NULL,
  score DECIMAL(10,2) NULL DEFAULT 0.00,
  `total` DECIMAL(10,2) NULL DEFAULT 0.00,
  total_marks DECIMAL(10,2) NULL DEFAULT 10.00,
  accuracy DECIMAL(10,2) NULL DEFAULT 0.00,
  time_taken VARCHAR(64) NULL,
  tab_switch_count INT NULL DEFAULT 0,
  fullscreen_exit_count INT NULL DEFAULT 0,
  solutions JSON NULL,
  photo LONGTEXT NULL,
  `timestamp` VARCHAR(128) NULL,
  created_at TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_results_roll (roll),
  INDEX idx_results_exam_id (exam_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
